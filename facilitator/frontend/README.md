# Facilitator frontend

The React single-page app of the FactoryHorde facilitator: the six-step wizard at `/` and the public build
page at `/b/<share token>`. It talks only to the Django API under `/api/v0/`; see `../README.md` for the
backend and the API it serves.

## Requirements

- Node.js 26 and npm 11.
- `.npmrc` sets `min-release-age=7`: npm installs only package versions published at least seven days ago.
  Keep it when adding dependencies, and commit `package-lock.json`.

## Install

```sh
cd facilitator/frontend
npm ci
```

## Run against the Django dev server

Start the backend on `http://localhost:8000` as described in `../README.md`, then:

```sh
npm run dev
```

Open `http://localhost:5173/`. The Vite dev server proxies `/api` to `http://localhost:8000` and keeps the
browser's `Host` header, so Django's session and CSRF checks treat the requests as same-origin.

## Scripts

| Command             | What it does                                                          |
|---------------------|-----------------------------------------------------------------------|
| `npm run dev`       | Vite dev server with hot reload.                                      |
| `npm run build`     | Type check, then build `dist/index.html` and `dist/assets/*`.         |
| `npm run lint`      | ESLint with typescript-eslint (type-aware) and the React hooks rules. |
| `npm run typecheck` | TypeScript in strict mode, without emitting files.                    |
| `npm test`          | Vitest once, in jsdom, on at most two worker threads.                 |

## Production build

`npm run build` writes assets under `dist/` with the public path `/static/`; Django's `collectstatic`
publishes them there and the SPA view returns `dist/index.html`. The production Content Security Policy
allows scripts, styles and fonts only from `'self'`, which the build respects:

- styles are plain CSS files, never injected at runtime or set inline;
- fonts and icons are files or inline SVG elements, never `data:` URIs (`build.assetsInlineLimit: 0`);
- factory-written markdown is rendered without raw HTML, and an image shows only its alt text.

## Code layout

| Directory       | Role                                                                                      |
|-----------------|-------------------------------------------------------------------------------------------|
| `src/api`       | Typed API client: request shapes, CSRF header, error types and user-facing error messages. |
| `src/domain`    | Pure rules and formatting: wizard steps, brief sections, build phases, money, sizes, time. |
| `src/state`     | TanStack Query hooks: queries with polling, project mutations, step navigation.           |
| `src/features`  | One folder per screen or part of one: wizard steps, brief card, build view, delivery page. |
| `src/layout`    | Page frame: header, saved notice, loading and error pages.                                |
| `src/ui`        | Reusable components without domain knowledge: dialog, radio card, markdown, icons.        |
| `src/test`      | Test setup, the fake API installed as `fetch`, and data fixtures.                         |

## Behaviour worth knowing

- The project is polled every 2 s while a factory reply is pending and every 5 s while a build may still
  change; polling stops in background tabs.
- The wizard requests the catalog and the project in parallel and shows a step once both have arrived.
  Changes need the `csrftoken` cookie, which Django sets with the page in production and with the catalog
  response under the Vite dev server.
- Project changes run one at a time in the order they were made (a shared TanStack mutation scope).
- Step 3 saves the name and description once typing pauses for 800 ms, and before a brief card link moves the
  wizard to another step, so that move sees the new text. A save sends the text as it is when the save starts,
  so a save waiting behind earlier changes never sends replaced text. When the page is hidden or closed while
  the latest edit is unsaved, the text is sent at once, outside the queue, as a `keepalive` request that
  outlives the page; nothing is sent while Start over discards the project. Without unsaved edits the fields
  show the facilitator's copy, so a tab left open shows text saved in another tab.
- Step 3's unsaved text stays in `localStorage` per project, with every text the facilitator may hold: its
  copy as the page last saw it and the text of each save the page sent but never saw answered. After a reload
  the text is shown and saved again while the facilitator holds one of those texts, and dropped otherwise, as
  when another tab saved different text. An unsent chat message is kept there per project too, and Start over
  removes both. The API key is never stored and is cleared from the form as soon as the build order is sent.

## Tests

Tests render the app with a fake API (`src/test/fakeApi.ts`) that records every request; a request without a
prepared answer fails the test. Data comes from the builders in `src/test/fixtures.ts`. Use the `test`
exported by `src/test/renderApp.tsx` to get the `api` fixture.
