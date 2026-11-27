// Server-side sessions. The browser holds only a random id in an httpOnly
// cookie; the person's tokens and their conversations stay here.
//
// In memory: one replica, and a restart signs everyone out (the agent's own
// sessions are in memory too). For more, put this behind a shared store.

import { randomBytes, randomUUID } from "node:crypto";
import type { Confirmation } from "./a2a.ts";

export interface Tokens {
  accessToken: string;
  refreshToken?: string;
  idToken?: string;
  /** epoch seconds */
  expiresAt: number;
}

export interface Conversation {
  id: string;
  /** The A2A context id. Created here, never taken from the browser: the agent
   * keys its sessions by it, so a guessed or copied id must not reach another
   * person's conversation. */
  contextId: string;
  /** Confirmations the agent is waiting for, by call id. */
  pending: Map<string, Confirmation>;
  busy: boolean;
}

export interface Session {
  id: string;
  /** `sub` of the ID token: the person this session belongs to */
  subject: string;
  name: string;
  tokens: Tokens;
  conversations: Map<string, Conversation>;
  lastSeen: number;
}

/** A login in progress: what the callback must check. */
export interface LoginState {
  state: string;
  nonce: string;
  codeVerifier: string;
  created: number;
}

const LOGIN_TTL_MS = 10 * 60 * 1000;
const MAX_CONVERSATIONS = 50;

export class SessionStore {
  private sessions = new Map<string, Session>();
  private logins = new Map<string, LoginState>();
  private readonly idleMs: number;
  private readonly now: () => number;

  constructor(idleSeconds: number, now: () => number = Date.now) {
    this.idleMs = idleSeconds * 1000;
    this.now = now;
  }

  static newId(): string {
    return randomBytes(32).toString("base64url");
  }

  startLogin(login: Omit<LoginState, "created">): string {
    this.sweep();
    const id = SessionStore.newId();
    this.logins.set(id, { ...login, created: this.now() });
    return id;
  }

  /** The login state, once: a second callback with the same cookie fails. */
  takeLogin(id: string | undefined): LoginState | undefined {
    if (!id) return undefined;
    const login = this.logins.get(id);
    this.logins.delete(id);
    if (!login || this.now() - login.created > LOGIN_TTL_MS) return undefined;
    return login;
  }

  create(subject: string, name: string, tokens: Tokens): Session {
    this.sweep();
    const session: Session = {
      id: SessionStore.newId(),
      subject,
      name,
      tokens,
      conversations: new Map(),
      lastSeen: this.now(),
    };
    this.sessions.set(session.id, session);
    return session;
  }

  get(id: string | undefined): Session | undefined {
    if (!id) return undefined;
    const session = this.sessions.get(id);
    if (!session) return undefined;
    if (this.now() - session.lastSeen > this.idleMs) {
      this.sessions.delete(id);
      return undefined;
    }
    session.lastSeen = this.now();
    return session;
  }

  delete(id: string | undefined): void {
    if (id) this.sessions.delete(id);
  }

  newConversation(session: Session): Conversation {
    if (session.conversations.size >= MAX_CONVERSATIONS) {
      // Drop the oldest idle one; Map keeps insertion order.
      for (const [id, c] of session.conversations) {
        if (!c.busy) {
          session.conversations.delete(id);
          break;
        }
      }
    }
    const conversation: Conversation = { id: randomUUID(), contextId: randomUUID(), pending: new Map(), busy: false };
    session.conversations.set(conversation.id, conversation);
    return conversation;
  }

  private sweep(): void {
    const now = this.now();
    for (const [id, s] of this.sessions) if (now - s.lastSeen > this.idleMs) this.sessions.delete(id);
    for (const [id, l] of this.logins) if (now - l.created > LOGIN_TTL_MS) this.logins.delete(id);
  }
}
