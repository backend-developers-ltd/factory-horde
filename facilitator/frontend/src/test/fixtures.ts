import type {
  Build,
  BuildFactory,
  Catalog,
  ChainFactory,
  ChainStatus,
  Interview,
  InterviewMessage,
  InterviewOption,
  PaymentMethod,
  Plan,
  Project,
  ProjectVersion,
  Scores,
} from "../api/types";

export const PROJECT_ID = "5b0c7a52-3f1e-4c55-9d3a-2a1f6f0e8c11";
export const SHARE_TOKEN = "q3J8mXo2LrT5vYbN1sKdWfGh0aZcEuPi4lRjVnMwBxs";
export const PRIVATE_TOKEN = "Zt7pQe2yWm9cK4rHs1bLvXa6uNdGj3oFi8kRgYw0TqE";

/** The factory that runs the session's interview and builds: a made-up miner with a made-up image. */
export const PIPELINE_FACTORY: BuildFactory = {
  miner_hotkey: "5F3xwqxpCpTNfLy9N9k96QcLM6zBJX1PFrArye9BScYKN9aB",
  image: "ghcr.io/owner/fh-miner-pipeline@sha256:1a2b3c63f64a5cb7568a3322c8ad82692412a2012201f60a6cdcfc23aa8cda5b",
};

const ONESHOT_FACTORY: BuildFactory = {
  miner_hotkey: "5Dq1wcYKn2XeweGCNHjksW5hth6cyZrG3QY3WJFwHczZZk2P",
  image: "ghcr.io/owner/fh-miner-oneshot@sha256:9f8e7d98911dd7e1a00e78f07b8d1f0f15f7d64c7a5947856279939eb0a71470",
};

const OPENHANDS_FACTORY: BuildFactory = {
  miner_hotkey: "5Hm7pJAstusgKTtws51mKsToKepRK4eNy4xWSoy1rB3Qcw4Z",
  image: "ghcr.io/owner/fh-miner-openhands@sha256:44aa0b2b9955957178df98cc1a29dedcdc5cca96c1d79739660a378d27ccaddf",
};

/** Refinery as the facilitator last read it: the best factory is in use. */
export function chainFixture(overrides: Partial<ChainStatus> = {}): ChainStatus {
  const factories: ChainFactory[] = [
    { ...PIPELINE_FACTORY, incentive: 0.9, state: "in_use" },
    { ...ONESHOT_FACTORY, incentive: 0.05, state: null },
    { ...OPENHANDS_FACTORY, incentive: 0.05, state: null },
  ];
  return {
    chain: "refinery",
    netuid: 11,
    mechanism_id: 0,
    block: 1234567,
    read_at: "2026-12-07T17:40:00Z",
    factories,
    ...overrides,
  };
}

export const BYOK: PaymentMethod = {
  code: "byok",
  label: "Bring your own key",
  description:
    "Paste a Claude API key from Claude Console, or an OpenRouter API key. The factory uses it for this build only.",
  requires_api_key: true,
};

export const FREE: PaymentMethod = {
  code: "free",
  label: "Free of charge",
  description: "For internal testing. The facilitator pays for this build with its own key.",
  requires_api_key: false,
};

export function catalogFixture(overrides: Partial<Catalog> = {}): Catalog {
  return {
    experience_levels: [
      {
        code: "layman",
        label: "Layman",
        tagline: "I know what I want, not how it gets built. Plain words, please.",
        audience: "Little or no technical experience · shop owner, office manager",
        example_questions: [
          "What should a visitor be able to do on your site?",
          "Do you have a logo or photos you'd like to use?",
          "Should people be able to contact you from the site?",
        ],
      },
      {
        code: "intermediate",
        label: "Intermediate",
        tagline: "I work with developers and know the basic terms.",
        audience: "Some technical understanding · designer, product owner",
        example_questions: [
          "Which pages should the site have?",
          "Should the menu be editable without a developer?",
          "Which devices matter most to your visitors?",
        ],
      },
      {
        code: "expert",
        label: "Expert",
        tagline: "I build software myself. Be precise.",
        audience: "Developers, engineers and other technical roles · engineer, technical lead",
        example_questions: [
          "Which framework and hosting target do you prefer?",
          "Do you need server-side rendering?",
          "What are the accessibility requirements?",
        ],
      },
    ],
    app_types: [
      {
        code: "static_website",
        label: "Static website",
        description: "Pages that show information, like a menu, opening hours or a portfolio. No logins or stored data.",
      },
      {
        code: "full_stack_web_app",
        label: "Full-stack web app",
        description: "An app where people sign in, enter data and see it saved, like a booking or inventory tool.",
      },
    ],
    payment_methods: [BYOK],
    limits: { name_max_length: 120, description_max_length: 10_000, message_max_length: 4_000 },
    ...overrides,
  };
}

let nextMessageId = 1;

function message(fields: Pick<InterviewMessage, "author" | "kind" | "text"> & Partial<InterviewMessage>): InterviewMessage {
  nextMessageId += 1;
  return {
    id: nextMessageId,
    suggestions: [],
    options: [],
    is_current_proposal: false,
    created_at: "2026-12-03T10:00:00Z",
    ...fields,
  };
}

export const question = (text: string, suggestions: string[] = []) =>
  message({ author: "factory", kind: "question", text, suggestions });

export const questionWithOptions = (text: string, suggestions: string[], options: InterviewOption[]) =>
  message({ author: "factory", kind: "question", text, suggestions, options });

export const answer = (text: string) => message({ author: "customer", kind: "answer", text });

export const proposal = (text: string, current: boolean) =>
  message({ author: "factory", kind: "proposal", text, is_current_proposal: current });

export const refusal = (text: string) => message({ author: "factory", kind: "refusal", text });

export const finishRequest = () =>
  message({ author: "customer", kind: "finish", text: "That's enough, show me the plan." });

export const briefChange = (text: string) => message({ author: "customer", kind: "brief_change", text });

export function interviewFixture(overrides: Partial<Interview> = {}): Interview {
  return {
    status: "not_started",
    error: null,
    can_send: false,
    can_finish: false,
    can_retry: false,
    messages: [],
    ...overrides,
  };
}

export function planFixture(overrides: Partial<Plan> = {}): Plan {
  return {
    message_id: 90,
    summary: "A single-page site with opening hours and today's offer.",
    specification: "## What's on the page\n\n- Opening hours for every day of the week\n- Today's offer",
    estimated_cost: { amount: "5.00", currency: "USD" },
    later_changes: [],
    ...overrides,
  };
}

export function buildFixture(overrides: Partial<Build> = {}): Build {
  return {
    share_token: SHARE_TOKEN,
    status: "running",
    status_known: true,
    error: null,
    project_name: "Maple Street Bakery",
    app_type: "static_website",
    summary: "A single-page site with opening hours and today's offer.",
    specification: "## What's on the page\n\n- Opening hours for every day of the week",
    estimated_cost: { amount: "5.00", currency: "USD" },
    payment_method: "byok",
    paid_with: null,
    progress: [
      { time: "2026-12-03T10:15:00Z", text: "Planning the project" },
      { time: "2026-12-03T10:21:00Z", text: "Writing the code" },
    ],
    created_at: "2026-12-03T10:15:00Z",
    finished_at: null,
    deadline: null,
    archive: null,
    run_instructions: null,
    site_url: null,
    factory: PIPELINE_FACTORY,
    version: null,
    change_request: null,
    ...overrides,
  };
}

/** A completed build of the bakery website, ready to download. */
export function completedBuildFixture(overrides: Partial<Build> = {}): Build {
  return buildFixture({
    status: "completed",
    progress: [
      { time: "2026-12-03T10:15:00Z", text: "Planning the project" },
      { time: "2026-12-03T10:21:00Z", text: "Writing the code" },
      { time: "2026-12-03T10:50:00Z", text: "Packing the files" },
    ],
    finished_at: "2026-12-03T10:52:00Z",
    deadline: "2026-12-03T11:15:00Z",
    archive: {
      filename: "maple-street-bakery.zip",
      size_bytes: 2_400_000,
      download_url: `/api/v0/builds/${SHARE_TOKEN}/archive/`,
    },
    run_instructions: "1. Unzip the file.\n2. Open index.html in your browser to see the site.",
    ...overrides,
  });
}

export function versionFixture(number: number, overrides: Partial<ProjectVersion> = {}): ProjectVersion {
  return {
    number,
    share_token: `version-${String(number)}-share-token`,
    change_request: null,
    finished_at: "2026-12-03T10:52:00Z",
    archive: {
      filename: "maple-street-bakery.zip",
      size_bytes: 2_400_000,
      download_url: `/api/v0/builds/version-${String(number)}-share-token/archive/`,
    },
    site_url: `/api/v0/project/builds/version-${String(number)}/site/`,
    current: false,
    ...overrides,
  };
}

/** A project with nothing chosen yet. */
export function projectFixture(overrides: Partial<Project> = {}): Project {
  return {
    id: PROJECT_ID,
    step: "experience",
    experience_level: null,
    app_type: null,
    name: "",
    description: "",
    locked: false,
    interview: interviewFixture(),
    plan: null,
    can_review: false,
    build: null,
    versions: [],
    can_change: false,
    private_token: null,
    ...overrides,
  };
}

/** A project whose brief is complete: level, app type, name and description. */
export function briefedProjectFixture(overrides: Partial<Project> = {}): Project {
  return projectFixture({
    step: "idea",
    experience_level: "layman",
    app_type: "static_website",
    name: "Maple Street Bakery",
    description: "A simple website for my bakery, so people can see what we sell and when we're open.",
    ...overrides,
  });
}

export const ALICE = "5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY";
export const BOB = "5FHneW46xGXgs5mUiveU4sbTyGBzmstUspZC92UhjJM694ty";
export const CHARLIE = "5FLSigC9HGRKVhB9FiEo4Y3koPsNmBmLJbpXg2mp1hXcS59Y";
export const DAVE = "5DAAnrj7VHTznn2AWBemMuyBwZWs6FNFjdyVXUeYum3PTXFy";

/**
 * The dashboard after two rounds, as `GET subnet/` returns it in the backend's `subnet/tests/test_dashboard.py`,
 * except that the latest round is recent, so not stale. Bob's factory is a new version in the second round.
 */
export function scoresFixture(overrides: Partial<Scores> = {}): Scores {
  return {
    validator: { hotkey: "5HGjWAeFDfFCWPsjFQdVV2Msvz2XtMktvgocEZcCj68kUMaw" },
    latest: {
      sequence: 2,
      completed_at: "2026-10-01T16:00:30Z",
      netuid: 12,
      mechanism_id: 1,
      judge_mode: "review",
      winner: BOB,
      miners: [
        {
          hotkey: BOB,
          uid: 3,
          factory: {
            image: `ghcr.io/example/other-factory@sha256:${"1".repeat(64)}`,
            name: "example/other-factory",
          },
          score: 0.9,
          categories: { "task-requirements": 1.0, "visual-v1": 0.9, "wayfinding-v1": 0.8 },
          outcome: "scored",
          new_version: true,
          points: null,
          build_seconds: null,
          rank: null,
        },
        {
          hotkey: ALICE,
          uid: 2,
          factory: {
            image: `ghcr.io/example/factory@sha256:${"a".repeat(64)}`,
            name: "example/factory",
          },
          score: 0.6,
          // reported by a validator that leaves categories out
          categories: null,
          outcome: "scored",
          new_version: false,
          points: null,
          build_seconds: null,
          rank: null,
        },
        {
          hotkey: DAVE,
          uid: 5,
          factory: {
            image: `ghcr.io/example/fourth-factory@sha256:${"f".repeat(64)}`,
            name: "example/fourth-factory",
          },
          score: null,
          categories: null,
          outcome: "missing_result",
          new_version: false,
          points: null,
          build_seconds: null,
          rank: null,
        },
      ],
      stale: false,
    },
    history: [
      {
        sequence: 1,
        completed_at: "2026-10-01T14:00:30Z",
        winner: ALICE,
        scores: [
          { hotkey: DAVE, factory: "example/fourth-factory", score: null, categories: null, new_version: false },
          {
            hotkey: BOB,
            factory: "example/other-factory",
            score: 0.5,
            categories: { "task-requirements": 0.5, "visual-v1": 0.5 },
            new_version: false,
          },
          { hotkey: CHARLIE, factory: "example/third-factory", score: null, categories: null, new_version: false },
          {
            hotkey: ALICE,
            factory: "example/factory",
            score: 0.75,
            categories: { "task-requirements": 1.0, "visual-v1": 0.5 },
            new_version: false,
          },
        ],
      },
      {
        sequence: 2,
        completed_at: "2026-10-01T16:00:30Z",
        winner: BOB,
        scores: [
          { hotkey: DAVE, factory: "example/fourth-factory", score: null, categories: null, new_version: false },
          {
            hotkey: BOB,
            factory: "example/other-factory",
            score: 0.9,
            categories: { "task-requirements": 1.0, "visual-v1": 0.9, "wayfinding-v1": 0.8 },
            new_version: true,
          },
          { hotkey: ALICE, factory: "example/factory", score: 0.6, categories: null, new_version: false },
        ],
      },
    ],
    ...overrides,
  };
}
