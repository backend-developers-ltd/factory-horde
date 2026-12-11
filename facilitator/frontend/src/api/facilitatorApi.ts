import type { ApiKey } from "./apiKey";
import { requestJson, requestNoContent, type RequestOptions } from "./client";
import type { Build, Catalog, ChainStatus, Project, ProjectChanges, ShareToken, Scores } from "./types";

/** A stock picked for the build and the customer's key to it. */
export interface StockOrder {
  provider: string;
  /** Discarded as soon as the request is sent. */
  apiKey: ApiKey;
}

export interface BuildOrder {
  paymentMethod: string;
  /** Required by methods with `requires_api_key`; discarded as soon as the request is sent. */
  apiKey: ApiKey | null;
  /** Null when no stock is picked. */
  stock: StockOrder | null;
}

/** Typed calls of the facilitator API; the project is the one that belongs to the browser session. */
export const facilitatorApi = {
  getCatalog: () => requestJson<Catalog>("GET", "catalog/"),

  /** Null when the session has no project yet: the wizard then starts as a blank draft. */
  getProject: () => requestJson<Project | null>("GET", "project/"),

  /** Creates the project when the session has none. */
  updateProject: (changes: ProjectChanges, options?: RequestOptions) =>
    requestJson<Project>("PATCH", "project/", changes, options),

  startOver: () => requestNoContent("DELETE", "project/"),

  /** Enters the interview: starts it, or sends the factory the changes made to the brief since its last reply. */
  openInterview: () => requestJson<Project>("POST", "project/interview/"),

  sendMessage: (text: string) => requestJson<Project>("POST", "project/interview/messages/", { text }),

  finishInterview: () => requestJson<Project>("POST", "project/interview/finish/"),

  retryInterview: () => requestJson<Project>("POST", "project/interview/retry/"),

  startBuild: (order: BuildOrder) => {
    const body = {
      payment_method: order.paymentMethod,
      api_key: order.apiKey?.reveal(),
      ...(order.stock && { stock: { provider: order.stock.provider, api_key: order.stock.apiKey.reveal() } }),
    };
    const response = requestJson<Project>("POST", "project/build/", body);
    order.apiKey?.discard();
    order.stock?.apiKey.discard();
    return response;
  },

  getBuild: (shareToken: ShareToken) =>
    requestJson<Build>("GET", `builds/${encodeURIComponent(shareToken)}/`),

  /** Answers 404 when the facilitator follows no chain, so it is asked only when the page names one. */
  getChain: () => requestJson<ChainStatus>("GET", "chain/"),

  getScores: () => requestJson<Scores>("GET", "scores/"),
};
