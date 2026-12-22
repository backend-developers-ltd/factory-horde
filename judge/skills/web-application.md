# Web application evaluation

The controller built the project's `Dockerfile` and started it; your first step shows the result. The application answers at `http://localhost/` in your sandbox. Read its source in `/app` to learn its routes, forms and data, but judge what the running application does. Never start the project yourself.

Drive it with headless Chromium through a Python Playwright harness (`from playwright.sync_api import sync_playwright`), run as `python -` with stdin under `timeout` with a bound you choose. Use a fixed viewport such as 1280x800, and also a narrow one such as 390x844 when the task asks for mobile use. Give navigation and waits their own timeouts. In each harness record `console` errors, `pageerror` exceptions and failed or non-2xx requests, and print them with the values you assert, so the capture explains what happened. Locate elements by role, label or visible text. `urllib.request` with a cookie jar suits checks of plain requests, such as whether a page or an API refuses a visitor who is not signed in.

Use one browser context per user: contexts in one browser have separate cookies and storage, so two of them are two people. Create the accounts and data you need through the interface, with names that you can recognise later. Where the task has several users or roles, check both directions: what one user does appears to the others who should see it, and a user cannot see or change what belongs to someone else, also by opening its address directly. Exercise invalid input, duplicates and empty states where the task names them.

Verify every state change with a separate, later observation, for example a reload in a fresh context. To check that data lasts, use the app action with `["restart"]`, then read the data again in a new context. A restart replaces the application's container and keeps only what it stored in Postgres and Redis. It costs sandbox time, so make the changes that you want to verify first and restart once. Sessions may end with a restart unless the task says that they must not.

When a request fails or the application stops answering, use the app action with `["logs"]` before you blame it, and distinguish a mistake in your harness from a defect. No internet is available to the application: content that it loads from other hosts stays missing, and that is how it behaves in this evaluation.

Save screenshots with `page.screenshot(path="/tmp/shots/<name>.png")`, sized to the viewport or an element `clip`. Then use the view action on the file to see it. A screenshot is evidence of appearance; it never proves that an interaction worked.

When the task lists the `visual-v1` check, its criteria are graded before you start by a fixed routine, which renders the entry page at 1280x800 and 390x844 as a visitor who is not signed in. Its audit and three screenshots are among your first steps. They are absent from your criteria; do not assess appearance for them.
