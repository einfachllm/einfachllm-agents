// Sign-in at the person's IdP (Keycloak or Entra ID), as a confidential
// client with authorization code + PKCE. Both IdPs are plain OpenID Connect
// here; what differs is the scope that makes the agent the access token's
// audience (see Config.oidc.scope).

import * as client from "openid-client";
import type { Config } from "./config.ts";
import type { LoginState, Tokens } from "./sessions.ts";

export interface Person {
  subject: string;
  name: string;
}

/** What app.ts needs from the IdP; tests use a fake. */
export interface Idp {
  /** The IdP URL to send the browser to, and what the callback must check. */
  begin(): Promise<{ url: URL; login: Omit<LoginState, "created"> }>;
  /** Redeems the code of a callback; throws when anything does not match. */
  finish(callbackUrl: URL, login: LoginState): Promise<{ person: Person; tokens: Tokens }>;
  refresh(tokens: Tokens): Promise<Tokens>;
  /** RP-initiated logout at the IdP, or undefined when it has none. */
  logoutUrl(tokens: Tokens): URL | undefined;
}

function toTokens(t: client.TokenEndpointResponse & client.TokenEndpointResponseHelpers, previous?: Tokens): Tokens {
  return {
    accessToken: t.access_token,
    // A refresh may or may not rotate the refresh token, and Entra repeats no
    // ID token: keep the earlier ones then.
    refreshToken: t.refresh_token ?? previous?.refreshToken,
    idToken: t.id_token ?? previous?.idToken,
    expiresAt: Math.floor(Date.now() / 1000) + (t.expiresIn() ?? 300),
  };
}

export async function discoverIdp(config: Config): Promise<Idp> {
  const { oidc } = config;
  const redirectUri = new URL("/auth/callback", config.appUrl).href;
  const logoutRedirect = new URL("/", config.appUrl).href;
  const server = await client.discovery(oidc.issuer, oidc.clientId, oidc.clientSecret, undefined, {
    execute: oidc.allowHttp ? [client.allowInsecureRequests] : [],
    timeout: 10,
  });

  return {
    async begin() {
      const codeVerifier = client.randomPKCECodeVerifier();
      const login = { state: client.randomState(), nonce: client.randomNonce(), codeVerifier };
      const url = client.buildAuthorizationUrl(server, {
        redirect_uri: redirectUri,
        scope: oidc.scope,
        response_type: "code",
        code_challenge: await client.calculatePKCECodeChallenge(codeVerifier),
        code_challenge_method: "S256",
        state: login.state,
        nonce: login.nonce,
      });
      return { url, login };
    },

    async finish(callbackUrl, login) {
      const t = await client.authorizationCodeGrant(server, callbackUrl, {
        pkceCodeVerifier: login.codeVerifier,
        expectedState: login.state,
        expectedNonce: login.nonce,
        idTokenExpected: true,
      });
      const claims = t.claims();
      if (!claims) throw new Error("the IdP returned no ID token");
      const name = [claims.name, claims.preferred_username, claims.email, claims.sub].find(
        (v): v is string => typeof v === "string" && v !== "",
      );
      return { person: { subject: claims.sub, name: name ?? claims.sub }, tokens: toTokens(t) };
    },

    async refresh(tokens) {
      if (!tokens.refreshToken) throw new Error("no refresh token");
      // Entra needs the scope again to issue the token for the same resource.
      const t = await client.refreshTokenGrant(server, tokens.refreshToken, { scope: oidc.scope });
      return toTokens(t, tokens);
    },

    logoutUrl(tokens) {
      if (!server.serverMetadata().end_session_endpoint) return undefined;
      const params: Record<string, string> = { post_logout_redirect_uri: logoutRedirect, client_id: oidc.clientId };
      if (tokens.idToken) params.id_token_hint = tokens.idToken;
      return client.buildEndSessionUrl(server, params);
    },
  };
}
