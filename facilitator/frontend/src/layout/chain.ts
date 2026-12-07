/** The chains a facilitator can serve; Django names its own in the `facilitator-chain` meta tag of `index.html`. */
export type Chain = "mainnet" | "refinery";

export const CHAIN_LABELS: Record<Chain, string> = { mainnet: "Mainnet", refinery: "Refinery" };

/** The chain named by the page, or null when it names none (the Vite dev server) or one this client does not know. */
export function servedChain(): Chain | null {
  const name = document.querySelector<HTMLMetaElement>('meta[name="facilitator-chain"]')?.content;
  return name !== undefined && Object.hasOwn(CHAIN_LABELS, name) ? (name as Chain) : null;
}
