// The command and Luau spelling endbotd sends for an operation answer.
export interface Equivalent {
  command: string;
  luau: string | null;
}

export function scriptText(luau: string): string {
  return "params {}\n\n" + luau + "\n";
}

/** The equivalent of one answer, or null when an older server or a malformed answer carries none. */
export function equivalentOf(answer: unknown): Equivalent | null {
  if (typeof answer !== "object" || answer === null) return null;
  const candidate = (answer as { equivalent?: unknown }).equivalent;
  if (typeof candidate !== "object" || candidate === null) return null;
  const { command, luau } = candidate as { command?: unknown; luau?: unknown };
  if (typeof command !== "string" || (typeof luau !== "string" && luau !== null)) return null;
  return { command, luau };
}
