const en = {
  signIn: "Sign in",
  signInLead: "Sign in with your company account. The agent then works with your rights, not its own.",
  signOut: "Sign out",
  loginExpired: "The sign-in took too long or was already used. Please try again.",
  loginFailed: "Sign-in failed.",
  newChat: "New conversation",
  placeholder: "What should the agent do? (Enter sends, Shift+Enter for a new line)",
  send: "Send",
  working: "The agent is working…",
  confirmTitle: "The agent wants to run a change",
  confirmLead: "This runs for real, with your rights. Check the values before you agree.",
  run: "Run it",
  decline: "Decline",
  confirmed: "You agreed.",
  declined: "You declined.",
  tool: "Tool",
  calls: "calls",
  result: "result",
  failed: "failed",
  you: "You",
  agentUnreachable: "The agent is not reachable right now.",
  forbidden: "You may not use this agent. Ask an administrator to add you to its delegation team.",
  expired: "Your sign-in expired. Please sign in again.",
  error: "Something went wrong:",
  stateFailed: "The run failed.",
  empty: "Ask the agent about your Helm releases, for example: “What is the status of release web in namespace demo?”",
};

type Key = keyof typeof en;

const de: Record<Key, string> = {
  signIn: "Anmelden",
  signInLead: "Melde dich mit deinem Firmenkonto an. Der Agent arbeitet dann mit deinen Rechten, nicht mit seinen eigenen.",
  signOut: "Abmelden",
  loginExpired: "Die Anmeldung hat zu lange gedauert oder wurde schon benutzt. Bitte noch einmal.",
  loginFailed: "Die Anmeldung ist fehlgeschlagen.",
  newChat: "Neues Gespräch",
  placeholder: "Was soll der Agent tun? (Enter sendet, Shift+Enter für eine neue Zeile)",
  send: "Senden",
  working: "Der Agent arbeitet…",
  confirmTitle: "Der Agent will eine Änderung ausführen",
  confirmLead: "Das läuft wirklich, mit deinen Rechten. Prüfe die Werte, bevor du zustimmst.",
  run: "Ausführen",
  decline: "Ablehnen",
  confirmed: "Du hast zugestimmt.",
  declined: "Du hast abgelehnt.",
  tool: "Tool",
  calls: "ruft auf",
  result: "Ergebnis",
  failed: "fehlgeschlagen",
  you: "Du",
  agentUnreachable: "Der Agent ist gerade nicht erreichbar.",
  forbidden: "Du darfst diesen Agenten nicht nutzen. Bitte einen Admin, dich in sein Delegation-Team aufzunehmen.",
  expired: "Deine Anmeldung ist abgelaufen. Bitte melde dich neu an.",
  error: "Etwas ist schiefgegangen:",
  stateFailed: "Der Lauf ist fehlgeschlagen.",
  empty: "Frag den Agenten nach deinen Helm-Releases, zum Beispiel: „Wie ist der Status von Release web im Namespace demo?“",
};

const lang = typeof navigator !== "undefined" && navigator.language.toLowerCase().startsWith("de") ? "de" : "en";
const table: Record<Key, string> = lang === "de" ? de : en;

export function t(key: Key): string {
  return table[key];
}

export const language = lang;
