# EnsignGrader

Local draft grading for Ensign Ponder assignments pasted from Canvas. An instructor supplies a rubric and a student's text; an Ollama model returns a score and criterion-by-criterion feedback for instructor review.

## Student writing coach

[EnsignWritingHelper](https://ensigngrader.fireboltservices.com/writing-helper/) is a separate student service. Students sign in with the shared class account, select one of the seven course weeks, paste their own draft, and receive a strength, two or three concrete revision priorities, a possible technical direction, and a reflection question. It never returns a score, rubric rating, or predicted grade. Its examples are suggestions to adapt only when true of the student's experience; it does not write a finished submission. The coach sends a draft to the private Ollama model and does not store drafts or coaching results. The endpoint permits 12 requests per client per hour and at most two concurrent model calls.

Only three active student sessions are allowed. A fourth sign-in displays a busy message. Sessions expire after 15 minutes without activity; the page warns users after 13 minutes and keeps the session alive while they actively work. Signing out releases a slot immediately. The student service has its own session cookie and does not accept the instructor grader's cookie.

The coach runs from `ensign_writing_helper` as the `ensignhelper` systemd user on local port 8083. Caddy routes `/writing-helper/` to it while keeping the instructor grader on `/`. It reads only `examples/weeks.json` and has a separate environment file containing `OLLAMA_URL`, `OLLAMA_MODEL`, `HELPER_USER`, and `HELPER_PASSWORD`; it has no access to the grading database or instructor credentials. Use `python3 -m ensign_writing_helper.web` to run it locally after setting those environment variables. Its service example is [deploy/ensignwritinghelper.service](deploy/ensignwritinghelper.service).

## Run

Install [Ollama](https://ollama.com/), run `ollama pull phi4:14b`, and start its local server. Then, from this directory:

```sh
python3 -m ensign_grader --rubric examples/rubric.json --out feedback
```

Paste the Canvas submission and press Ctrl-D on a new line to finish. The grader writes `feedback.json` and `feedback.md`. To grade a saved text file, pass its path as the final argument. Use `--model` to choose another installed model or `--ollama-url` to use another trusted Ollama server. Student text is sent to that server, so use a local server if the submission must stay on your machine.

The shared Canvas rubric is in `examples/rubric.json`: Life Experience Reflection (10 points), Connection Between Spiritual and Technical Concepts (15 points), and Depth of Exploration (15 points). It includes the five Canvas ratings and their original point values. The instructor scoring guide allows whole-point recommendations anywhere within each area, including below a Canvas rating's listed points for minimal effort; EnsignGrader derives descriptive rating names from those scores. The grading instructions capture the student guidance, including that weekly questions are starting points rather than a required checklist. Scores are drafts: review them before posting grades or sharing feedback.

The grading result separates third-person teacher notes and recommended scores from one editable student-feedback paragraph addressed directly to the student as “you.” If the model writes the student paragraph in third person, the app rewrites that paragraph before showing it; the teacher notes and scores stay as they were. The student paragraph includes a consistent AI disclosure and can be copied into Canvas with one button. Review and edit it before sharing; downloaded JSON includes the current edited paragraph.

While grading, the browser shows a spinner and elapsed time. If a response takes more than 12 seconds, it checks Ollama reachability and displays a connection warning if needed; model and network errors appear in a separate error panel. After a successful **Finalize grade & prepare next**, the graded student's pasted submission is cleared and the box receives focus. The selected course week and completed feedback remain visible. If new text was entered into the box since the grade was generated, it is preserved.

The instructor page shows a persistent grading-model status banner. It checks the grader-to-Ollama connection when the page opens and every 30 seconds, with a manual **Check again** button. When the model is unavailable, the banner explains the outage and the Grade button is disabled until the connection recovers. A failed connection check during grading also updates the banner; the in-flight request continues so a transient outage can recover.

Under **Recent grading patterns**, an instructor-only table lists grades finalized in the last 24 hours with local timestamp, course week, and the final score entered in EnsignGrader. It loads when the page opens and refreshes after **Finalize grade & prepare next** and when the class summary is requested. Unfinalized recommendations are excluded from this receipt table, though the class summary can still include them. The table does not contain student names or pasted submissions and does not imply a score was posted to Canvas.

For weak spiritual-technical connections, the grader is prompted to quote short student phrases when useful and suggest a concrete mechanism, action, and effect tied to that week's topic. Broad claims alone receive limited credit. A response under about 400 words can be a clue that examples and reflection need development, but there is no word minimum or automatic length deduction. `examples/weeks.json` includes instructor-only technical focus notes that are examples, not required answers. Week 1 now has two anonymized instructor calibration anchors: generic faith-and-effort statements plus named cloud platforms without a concrete technical action earned 10/40; a developed response with a PowerShell try/observe/correct practice, multiple distinct spiritual and ethical insights, and personal application warrants at least 35/40. The model first compares a Week 1 submission with these anchors, then grades it. The instructor supplied total anchors, so the area splits are illustrative. This avoids treating a reflective Week 1 prompt as if it required a low-level infrastructure configuration while preserving strict scoring for generic work. The browser review area lets the instructor enter whole-point area scores, ratings, the actual final total entered in Canvas, and a note explaining corrections. Corrections guide later grading prompts for the same week; they do not change the model weights. The last-24-hours view produces an editable Canvas announcement with exact saved submission counts, rubric averages, broad score ranges, growth themes, reflection questions, and an AI disclosure. Instructor-confirmed scores and model recommendations are labeled separately; the app never treats example announcement statistics as live class data.

Week 2 has one narrow instructor full-credit calibration for the confirmed exemplar: it combines an extended reflection on the talk's present relevance, several differentiated missionary workloads, CPU/RAM and hypervisor considerations, a firsthand Kali/VirtualBox/Wireshark practice, and lived mission record use. The app applies the instructor's 40/40 split only when all of those features are present in a substantial response. Other Week 2 work follows the ordinary rubric; the model's broad self-reported evidence-match flag no longer controls scores. Mentioning technical terms, adding a list of tools, or writing at length does not by itself earn full credit. The teacher still reviews every recommendation. Student feedback is checked against the submission to avoid claiming an unmentioned snapshot feature. Existing saved recommendations are not retroactively changed.

Qwen 3.5 was compared locally with Phi-4 on the AIPC's RTX 5080 (16 GB VRAM). Qwen 3.5 9B needs `think: false` and an 8,192-token context to return complete structured JSON for this long rubric. In that mode it matched the Week 1 anchors, but scored a developed Week 2 VM-lab reflection 22/40 where Phi-4 scored 31/40. With thinking enabled and a larger context, Qwen 3.5 9B scored that response 34/40 but took about 115 seconds. The installed Qwen 3.5 27B Q4 model gave it 31/40 with more specific feedback but took roughly 50 seconds; a weak Week 1 response took roughly 74 seconds. Phi-4 remains the instructor app's default pending stronger evidence that a Qwen variant improves the overall grading workflow.

After the Phi-4 draft appears, **Run deeper review** requests a separate Qwen 3.5 27B Q4 second opinion with thinking disabled. Its scores, reasoning, and student feedback appear beside the original. **Use Qwen suggestions in my decision** copies its area scores, ratings, and student feedback into the editable review; the instructor can change them before finalizing. The second opinion does not create a saved grade or add to 24-hour trends. Only one deep request runs at a time, and a spinner, elapsed timer, and error panel show its status.

Run `python3 -m unittest discover -s tests -v` to test the workflow without a downloaded model.

## Hosted application

The [instructor grader](https://ensigngrader.fireboltservices.com/) runs on an Ubuntu VM behind Caddy. The VM connects to Ollama on its Windows host over a private network.

Set the following variables in the service environment and keep credentials outside the repository.

- `GRADER_PASSWORD`: a strong instructor password. Required; the server refuses to start without it.
- `GRADER_USER`: the sign-in username (defaults to `instructor`).
- `GRADER_TEST_PASSWORD`: password for the separate `instructortestuser` account. Required.
- `OLLAMA_URL` points to the private Ollama endpoint reachable by the service.
- `OLLAMA_MODEL`: the installed model name (default `phi4:14b`).
- `GRADER_HOST` defaults to `127.0.0.1` for a reverse proxy on the same machine.
- `GRADER_PORT`: listening port (default `8080`).
- `GRADER_DB_PATH`: SQLite history path (default `/var/lib/ensigngrader/grades.sqlite3`). The systemd service creates a private state directory there.

Start with `python3 -m ensign_grader.web`. The reverse proxy must provide HTTPS. Sign-in creates an HttpOnly, Secure, SameSite session cookie. Concurrent sessions are supported. Signing out on one device leaves the others active. Sessions expire after 30 minutes without activity, with an on-page warning after 28 minutes. Signing out revokes the session. Grades, reviews, calibration examples, and 24-hour trends are scoped to the signed-in account; older records belong to `instructor`. The app page, assets, rubric, prompts, and grading API require that session. Five failed sign-ins from one client within five minutes temporarily block further attempts. Restrict access to Ollama to trusted systems. The app stores scores, short criterion feedback, and instructor notes to support calibration and summaries; it does not store pasted student submissions. Rows older than 90 days are pruned when a new grade is saved. The shared rubric is shown read-only and loaded from the server for every grading request. The public `/health` endpoint reports whether the web process is running; it does not check the model connection.

The browser UI includes a course week dropdown. All seven student-facing prompts are saved in `examples/weeks.json`. Selecting a week shows its prompt and sends the server's saved copy to Ollama with the shared rubric and submission. The selected week, title, prompt, and rubric are included in downloaded feedback JSON.

The Ubuntu services are named `aipc-grader` and `aipc-helper`. The live instance uses separate systemd units, code mounts and persistent data directories.

The browser UI is built with Python's standard library and static HTML/CSS/JavaScript, so there are no packages to install. To check it locally where socket binding is allowed, start the server and request `http://127.0.0.1:8080/health`.

For a standalone installation, adapt the example [systemd service](deploy/ensigngrader.service) and [Caddy configuration](deploy/Caddyfile) to the host.
