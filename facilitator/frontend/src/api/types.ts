/** Shapes of the facilitator HTTP API (`/api/v0/`), mirrored from the backend contract. */

export type WizardStep = "experience" | "app_type" | "idea" | "interview" | "review" | "build";

/** Steps reachable with `PATCH project/`; the interview is entered only through `POST project/interview/`. */
export type PatchableStep = Exclude<WizardStep, "interview">;

export type InterviewStatus =
  | "not_started"
  | "awaiting_reply"
  | "question"
  | "proposal"
  | "closed"
  | "failed";

export type MessageAuthor = "factory" | "customer";

export type MessageKind = "question" | "proposal" | "refusal" | "answer" | "finish" | "brief_change";

export type BuildStatus =
  | "starting"
  | "waiting"
  | "running"
  | "finishing"
  | "completed"
  | "failed"
  | "cancelled";

/** What the factory says paid for a build: its own account (no key reached it), or the kind of key it was given. */
export type PaidWith = "runner" | "subscription_token" | "openrouter_key" | "api_key";

/** Unguessable token in a build's share link (`/b/<token>`). */
export type ShareToken = string;

/** ISO 8601 timestamp. */
export type Timestamp = string;

export interface ExperienceLevel {
  code: string;
  label: string;
  tagline: string;
  audience: string;
  example_questions: string[];
}

export interface AppType {
  code: string;
  label: string;
  description: string;
}

export interface PaymentMethod {
  code: string;
  label: string;
  description: string;
  requires_api_key: boolean;
}

export interface CatalogLimits {
  name_max_length: number;
  description_max_length: number;
  message_max_length: number;
}

export interface Catalog {
  experience_levels: ExperienceLevel[];
  app_types: AppType[];
  /** Only the methods that are currently available. */
  payment_methods: PaymentMethod[];
  limits: CatalogLimits;
}

/** A decimal amount kept as text, so that no precision is lost, e.g. `{"amount": "5.00", "currency": "USD"}`. */
export interface Money {
  amount: string;
  currency: string;
}

export interface InterviewMessage {
  id: number;
  author: MessageAuthor;
  kind: MessageKind;
  text: string;
  suggestions: string[];
  is_current_proposal: boolean;
  created_at: Timestamp;
}

export interface Interview {
  status: InterviewStatus;
  error: string | null;
  can_send: boolean;
  can_finish: boolean;
  can_retry: boolean;
  messages: InterviewMessage[];
}

export interface Plan {
  message_id: number;
  summary: string;
  specification: string;
  estimated_cost: Money | null;
  /** Brief changes recorded after the factory closed the interview; they are appended to the build specification. */
  later_changes: string[];
}

export interface ProgressEntry {
  time: Timestamp;
  text: string;
}

export interface BuildArchive {
  filename: string;
  size_bytes: number;
  download_url: string;
}

export interface Build {
  share_token: ShareToken;
  status: BuildStatus;
  /** False when the factory has not reported on an active build for a while. */
  status_known: boolean;
  error: string | null;
  project_name: string;
  app_type: string;
  summary: string;
  specification: string;
  estimated_cost: Money | null;
  payment_method: string;
  /** Null until the factory reports it. */
  paid_with: PaidWith | null;
  progress: ProgressEntry[];
  created_at: Timestamp;
  finished_at: Timestamp | null;
  /** When the factory must finish the build, as last reported; null when the factory reported no time limit. */
  deadline: Timestamp | null;
  archive: BuildArchive | null;
  run_instructions: string | null;
  /** The factory the build was started on; null for a build that named none. */
  factory: BuildFactory | null;
}

/** A factory: a miner's hotkey (SS58) with the image it committed (`ghcr.io/…@sha256:<digest>`). */
export interface BuildFactory {
  miner_hotkey: string;
  image: string;
}

/** Why a factory is or is not in use; null when the facilitator never asked the runner about it. */
export type FactoryState = "in_use" | "no_interview" | "preparing" | "failed";

export interface ChainFactory extends BuildFactory {
  /** The miner's share of the mechanism's incentive, from 0 to 1. */
  incentive: number;
  state: FactoryState | null;
}

/** The last successful read of the chain the facilitator follows. */
export interface ChainStatus {
  chain: string;
  netuid: number;
  mechanism_id: number;
  /** Null, like `read_at`, before the first successful read. */
  block: number | null;
  read_at: Timestamp | null;
  /** Best first; empty before the first successful read. */
  factories: ChainFactory[];
}

export interface Project {
  id: string;
  step: WizardStep;
  experience_level: string | null;
  app_type: string | null;
  name: string;
  description: string;
  locked: boolean;
  interview: Interview;
  plan: Plan | null;
  can_review: boolean;
  /** The latest build of the project. */
  build: Build | null;
}

export interface ProjectChanges {
  experience_level?: string;
  app_type?: string;
  name?: string;
  description?: string;
  step?: PatchableStep;
}

/** Field errors of a 400 response, keyed by request field. */
export type FieldErrors = Record<string, string[]>;
