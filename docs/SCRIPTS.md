# Self-healing automation scripts

MobileDroid's take on RPA (the "automation flows" in tools like GeeLark):
the AI writes the flow, the flow runs without AI, and the AI only steps in
to fix a step that broke.

## How it works

1. **Record.** `POST /scripts/record` with a task ("Open Instagram, tap the
   + button, pick the latest photo, post it"). The AI agent does it once on a
   phone. Every tap is saved as *what* was tapped (resource ID, description
   or text from Android's UI tree), not where, the way Appium and Maestro
   select elements. The screen position is kept only as a fallback.
2. **Edit (optional).** `PUT /scripts/{id}` to swap a typed caption for
   `{{caption}}`, mark a popup step `"optional": true`, or add random waits
   (`"wait_ms": [800, 2500]`).
3. **Run.** `POST /scripts/{id}/run` with a `profile_id` and `variables`. No
   AI calls: the runner waits for each element in the UI tree, acts on it,
   and pauses a random human-like interval between steps.
4. **Repair.** If a step's element never appears (the app changed, a new
   popup), the runner sends that step, the error, the UI tree and a
   screenshot to the configured AI. It returns replacement steps, which are
   spliced in and saved as a new script version. Next run uses the fix with
   no AI. At most 3 repairs per run.
5. **OmniParser (optional).** Set `OMNIPARSER_URL` to a running
   [OmniParser](https://github.com/microsoft/OmniParser) server
   (`omnitool/omniparserserver`). When an element isn't in the UI tree
   (Flutter apps, games), it is looked for on the screenshot by its label
   before asking the AI.

AI cost scales with how often apps change, not with how many times a script
runs. Each script tracks runs, successes, repairs and AI tokens used.

## Step format

```json
{"action": "tap",
 "target": {"resource_id": "com.instagram.android:id/creation_tab",
            "content_desc": "Create", "label": "New post button", "index": 0},
 "point": [0.5, 0.95],
 "timeout_ms": 8000,
 "optional": false}
```

Actions: `tap`, `long_press`, `type` (`text`, optional `target` to focus),
`swipe` (`swipe: [x1, y1, x2, y2]` as screen fractions), `back`, `home`,
`enter`, `wait` (`wait_ms`: number or `[min, max]`), `launch` (`package`).

Code: `packages/api/src/automation/`.
