const MASK = "[hidden API key]";

/**
 * A customer's API key for the factory's AI provider.
 *
 * The key never appears in logs or serialised state, and `discard()` wipes it once the request carrying it is sent.
 */
export class ApiKey {
  #value: string;

  constructor(value: string) {
    this.#value = value;
  }

  /** True for an empty or whitespace-only key, which the facilitator rejects. */
  get isBlank(): boolean {
    return this.#value.trim() === "";
  }

  reveal(): string {
    return this.#value;
  }

  discard(): void {
    this.#value = "";
  }

  toString(): string {
    return MASK;
  }

  toJSON(): string {
    return MASK;
  }
}
