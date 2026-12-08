import type {
  Build,
  Catalog,
  Interview,
  InterviewMessage,
  PaymentMethod,
  Plan,
  Project,
} from "../api/types";

export const PROJECT_ID = "5b0c7a52-3f1e-4c55-9d3a-2a1f6f0e8c11";
export const SHARE_TOKEN = "q3J8mXo2LrT5vYbN1sKdWfGh0aZcEuPi4lRjVnMwBxs";

export const BYOK: PaymentMethod = {
  code: "byok",
  label: "Bring your own key",
  description:
    "Paste a Claude subscription token from claude setup-token, or an API key from Claude Console. " +
    "The factory uses it for this build only.",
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
    is_current_proposal: false,
    created_at: "2026-12-03T10:00:00Z",
    ...fields,
  };
}

export const question = (text: string, suggestions: string[] = []) =>
  message({ author: "factory", kind: "question", text, suggestions });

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
