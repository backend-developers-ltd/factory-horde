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

/** Unguessable token in the owner's private link (`/p/<token>`). */
export type PrivateToken = string;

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

/** An answer with a picture that a factory question offers; picking it sends its label as the customer's message. */
export interface InterviewOption {
  label: string;
  description: string | null;
  /** The picture's own address; null when the option has none. */
  image_url: string | null;
}

export interface InterviewMessage {
  id: number;
  author: MessageAuthor;
  kind: MessageKind;
  text: string;
  suggestions: string[];
  /** A question's answers with a picture, `[]` for any other message. */
  options: InterviewOption[];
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
  /** Where the owner opens the built website; null when there is none, and on the shared page. */
  site_url: string | null;
  /** The factory the build was started on; null for a build that named none. */
  factory: BuildFactory | null;
  /** Null until the build is a version, and on the shared page. */
  version: number | null;
  /** Null for a project's first build, and on the shared page. */
  change_request: string | null;
}

/** A completed build of the owner's project, numbered from 1. */
export interface ProjectVersion {
  number: number;
  share_token: ShareToken;
  change_request: string | null;
  finished_at: Timestamp | null;
  archive: BuildArchive | null;
  site_url: string | null;
  current: boolean;
}

/** A factory: a miner's hotkey (SS58) with the image it committed (`ghcr.io/…@sha256:<digest>`). */
export interface BuildFactory {
  miner_hotkey: string;
  image: string;
}

/** A listed factory's state: "in_use" for the factory in use, null for the others. */
export type FactoryState = "in_use";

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
  /** Newest first; empty until the first build's files are stored. */
  versions: ProjectVersion[];
  can_change: boolean;
  /** Null while the project has no build. */
  private_token: PrivateToken | null;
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

/** How a miner fared in a round, as the validator reported it. */
export type MinerOutcome = "scored" | "submission_rejected" | "evaluation_unavailable" | "missing_result";

/** A scored miner's factory image; `name` is its `OWNER/PACKAGE` path. */
export interface SubnetFactory {
  image: string;
  name: string;
}

export interface SubnetMiner {
  hotkey: string;
  uid: number;
  factory: SubnetFactory;
  /** Its round score, from 0 to 1: the mean of its category scores; null unless every task was scored. */
  score: number | null;
  /** Its score in each category (`task-requirements` and each check, such as `visual-v1`), from 0 to 1; null when
   * unscored or reported without categories. */
  categories: Record<string, number> | null;
  outcome: MinerOutcome;
  /** Its factory image differs from the one it had in its previous shown round. */
  new_version: boolean;
  /** Its average points per pair, out of 100, in total and per part; null unless it was compared head to head. */
  points: HeadToHeadPoints | null;
  /** Its mean build time over the round's tasks; null when not reported. */
  build_seconds: number | null;
  /** Its place in the round as the validator reports it, 1 for the winner; null when not reported. */
  rank: number | null;
}

/** A factory's points from the head-to-head comparison; a part is left out when it was not compared. */
export interface HeadToHeadPoints {
  total: number;
  looks?: number;
  function?: number;
  speed?: number;
  cost?: number;
}

export interface LatestRound {
  sequence: number;
  completed_at: Timestamp;
  netuid: number;
  mechanism_id: number;
  judge_mode: "review" | "fixture";
  /** The miner the validator gives the largest weight; null when no miner was scored. */
  winner: string | null;
  /** The best first; miners without a score last. */
  miners: SubnetMiner[];
  /** No newer round completed for several round lengths: the validator may have stopped reporting. */
  stale: boolean;
}

export interface MinerScore {
  hotkey: string;
  /** The factory's `OWNER/PACKAGE` name in that round. */
  factory: string;
  score: number | null;
  categories: Record<string, number> | null;
  /** Its factory image differs from the one it had in its previous shown round. */
  new_version: boolean;
}

export interface PastRound {
  sequence: number;
  completed_at: Timestamp;
  /** The miner the validator gave the largest weight in that round; null when no miner was scored. */
  winner: string | null;
  scores: MinerScore[];
}

export interface ReportingValidator {
  hotkey: string;
}

/** The subnet dashboard: the rounds of the one validator the facilitator takes reports from. */
export interface Scores {
  validator: ReportingValidator | null;
  latest: LatestRound | null;
  /** Oldest first, ending with the latest round. */
  history: PastRound[];
}
