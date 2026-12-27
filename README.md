# Arivazhai: the AAACET admission assistant (multimodal RAG chatbot)

A retrieval-augmented chatbot for **AAA College of Engineering and Technology (AAACET)** that answers questions from the
official website [aaaenggcoll.ac.in](https://aaaenggcoll.ac.in/), cites every source page, and shows relevant college
images (photos, posters, notices) alongside the answer.

* **Text:** Structure-Aware Recursive Chunking
* **Images:** Caption/OCR-Based Image Chunking
* **Retrieval:** Hybrid Retrieval, which fuses semantic search (Qdrant) and BM25 with Reciprocal Rank Fusion (RRF)
* **Answers:** grounded generation with Claude, with citations validated server-side; an extractive no-LLM fallback
* **Stack:** Python, FastAPI, Scrapy, Qdrant, BM25, BAAI/bge-m3, Claude (text + vision); the chat page is HTML, Tailwind CSS and plain JavaScript (no framework; the stylesheet is built once and committed)

| Answer with real campus photos | Exact intake table from the admission page |
|---|---|
| ![Hostel photos](docs/screenshots/real-photos.png) | ![Intake](docs/screenshots/real-intake.png) |

> Real answers from the shipped AAACET knowledge base in extractive mode (no API key). With `GEMINI_API_KEY` set,
> Gemini writes the answer from the same cited sources. The page layout, colours, fonts, logo, menu and footer were
> **measured from the official website** ([details](#matching-the-official-website)).

---

## Status

| Area | Status |
|---|---|
| **Knowledge base** | Crawled from https://aaaenggcoll.ac.in/ on 2026-10-18/19: **2,115 pages** (all 1,979 sitemap pages: main pages, department and lab pages, news posts, plus 69 PDFs) → 2,029 documents → **3,618 text chunks**; **4,785 images** (439 duplicates removed) with OCR text in 3,516. Shipped in `data/processed/`. |
| Retrieval quality on the real site | 35 labelled questions with the official pages that answer them (including every suggested question in the UI and a faculty-list question for each department), plus one off-topic question (`backend/eval/questions_aaacet.jsonl`): **Recall@1 = 0.71, Recall@3 = 0.97, Recall@5 = 0.97, MRR = 0.84**, image hit rate 1.0, with hybrid search and a semantic stand-in (all-MiniLM-L6-v2, the only model the build environment could download). Before the section-level chunking it was 0.77 / 0.97 / 0.97 / 0.87: two questions now get a matching section of another page first (the home page's "Hostel Facilities" box, a department's "Journal Editorial Board Member" list), while the answers themselves got much better (see the next row). Asked for a department's faculty, the extractive answer lists every name for all 10 departments, the main faculty list first (for CSE, EEE and Civil the visiting professors page is the top search hit, the faculty list second). Misses: "What courses does AAACET offer?" ("offer" matches a job-offer post) |
| Complete answers (no API key) | 60 questions written from the live website by someone who never saw this system, each with every fact a complete answer contains (2–6 per question, 245 facts; `backend/eval/facts_aaacet.jsonl`, `python -m rag.cli eval-facts --verbose`). Each fact is traced to where it is lost. Before: answers held **40%** of their facts; 32% were handed to the answer composer and left out, 22% were found but ranked below the results used, 6% were not in the knowledge base. After the fixes below: **74%** on the 40 questions used while fixing (was 44%; 21 complete answers, was 9) and **47%** on the 20 held-out questions never looked at (was 31%). What is left is mostly ranking (28% of held-out facts are found but ranked too low) and about 4% of facts that are only in scanned PDFs, images or a brochure the crawl never reached. |
| Answer quality (no API key) | 40 everyday questions, each with the fact a correct answer must contain (`backend/eval/answers_aaacet.jsonl`, `python -m rag.cli eval-answers`): **40/40** (was 18/40 before the tab, chunking and answer fixes below). 20 held-out questions written after tuning and never tuned on (`answers_aaacet_holdout.jsonl`): **19/20** (was 16/20). Measured with hybrid search (all-MiniLM-L6-v2 stand-in) in extractive mode. Page retrieval after these changes: Recall@1 0.71, Recall@3 0.97, MRR 0.84. |
| Official branding | Measured from the rendered site: red `#db2c1d` menu and buttons, white→indigo `#323496` header, gold `#e0ac2a` title box, `#151414` footer, Poppins / League Spartan, official logo, banner photo, full menu with dropdowns, contact details |
| Tests | 223 backend tests, 35 page unit tests (Vitest + jsdom on the real index.html and scripts), 65 Playwright tests on desktop, tablet and mobile |
| Embeddings | `bge-m3` (BGE-M3 via PyTorch, `requirements-ml.txt`) → falls back to **FastEmbed BGE-small** (`BAAI/bge-small-en-v1.5`, ONNX, installed by default, downloads ~70 MB on first start; `FASTEMBED_MODEL` selects another FastEmbed model) → falls back to an offline hashing embedder. The build environment could not download BGE weights; the hybrid numbers above use all-MiniLM-L6-v2 as a stand-in (a model of the same size class), so BGE-small itself is unmeasured. |
| AI answers (Gemini, or Claude) / vision descriptions | Implemented and unit-tested with mocked clients; the Gemini client was checked against the real API (it reports a wrong key clearly). Needs `GEMINI_API_KEY` (or `ANTHROPIC_API_KEY` for Claude; vision descriptions use Claude). Without a key the app answers in extractive mode (it quotes the most relevant sentences and tables). |
| Off-topic questions | With Claude, the model replies "not covered" via a `[[NO_ANSWER]]` marker. In extractive mode, an off-topic question that shares a word with some page may still get loosely related quotes. |
| Docker images / Compose | Written, but not built in the build environment (no Docker daemon). |

---

## Architecture

```mermaid
flowchart LR
  subgraph Ingestion["Ingestion (python -m rag.cli all)"]
    A[Scrapy crawler<br/>robots.txt, delays] --> B[HTML / PDF extractor<br/>headings, tables, links, images + context]
    B --> C[Boilerplate + duplicate removal]
    C --> D[Structure-aware recursive chunker]
    C --> E[Image stage<br/>download, validate, dedupe,<br/>OCR, optional vision description]
    E --> F[Caption/OCR image chunks]
    D & F --> G[Embedder<br/>BGE-M3 or hashing]
    G --> H[(Qdrant<br/>text + image collections)]
    D & F --> I[(BM25 indexes<br/>JSON)]
  end
  subgraph Serving["Serving (FastAPI)"]
    Q[Question] --> R[Semantic search] & S[BM25]
    R & S --> T[RRF fusion + dedupe<br/>+ optional reranker]
    T --> U[Image retrieval<br/>semantic + BM25 + page links → RRF]
    T & U --> V[Claude, grounded prompt<br/>or extractive fallback]
    V --> W[Citation + link validation]
  end
  H --> R
  I --> S
  W --> X[Chat page, HTML/CSS/JS: answer, sources, image cards]
```

### Text: Structure-Aware Recursive Chunking (`backend/rag/chunking/text_chunker.py`)
1. Each page is parsed in document order into heading / text / table blocks, with a heading stack. Every block records
   its heading path (`Page title > H1 > H2 > …`). Menus built from link cards (a list whose items are only a link
   around a heading, like each department's sub-page menu) are navigation, not headings, so a department's faculty
   table sits under "Artificial Intelligence and Data Science" rather than under the menu's last entry.
   A page's first heading followed directly by other headings (a department banner over its menu) stays the parent
   of everything below, even under same-level headings such as Civil's `<h2>ACADEMIC YEAR 2025 – 2026</h2>`.
   Table header rows written with `<td>` cells are recognised even with long labels, so every row reads
   `Name of the Faculty: Dr.M.Karuppasamy | Highest Degree: Ph.D. | …`.
   **Tab panels and accordions** (89 of the site's pages, e.g. the admission page's "Courses offered", "Management
   Quota", "TNEA B.E./B.Tech. Eligibility" tabs) are sections of their own, titled with their tab's name: one tab's
   headings never become the parents of the next tab's content.
   Links in the text and in table cells stay as Markdown (`[APPLY NOW](https://…/online-admission/)`,
   `Library photo: [CLICK HERE TO VIEW](https://…/CSE-LIBRARY.jpg)`), so answers can link the application form and
   show the photos a table links to; search (embeddings, BM25, chunk sizes) sees the link words without addresses.
   Accordion titles are kept although Elementor wraps them in a `…-title-header` class (it removed every bus route's
   name). Cards drawn as a run of headings with nothing under them (a department's labs, the college's mission
   points) become a bullet list of their section instead of being dropped as empty.
2. Blocks are grouped into sections by heading. **Every real section is its own chunk**, so a chunk is about one topic:
   only a short subsection joins its section, and one-line sections share a chunk with each other. (Merging every
   sibling section up to the chunk size mixed the admission page's tabs into one chunk, and answers quoted the wrong
   one.)
3. Oversized sections are split recursively: paragraphs/tables, then sentences, then words. The sentence splitter
   knows Indian academic abbreviations (B.E., Ph.D., Rs., Dr., …).
4. Tables are split only on row boundaries, and every piece repeats the header, so a row such as
   `Programme: B.Tech | Fee: Rs. 60,000` is never cut.
5. Consecutive pieces overlap by whole sentences (default 80 tokens; chunks default to 450 tokens, both configurable).
6. Each chunk stores its ID, text, page title, heading path, source URL, document ID, content hash, token count and
   duplicate URLs. Identical chunks found on several pages are stored once.

### Images: Caption/OCR-Based Image Chunking (`backend/rag/images/`)
* The extractor collects `<img>` tags (including lazy `data-src` and the largest `srcset` candidate), figure captions
  and CSS background banners. For each it records alt text, title, filename, nearest heading path, and the text before
  and after the image.
* Downloads are restricted to the allowed hosts and capped in size. Each file is verified with Pillow and stored under
  its SHA-256 (remote filenames are never used as paths). Exact duplicates are caught by SHA-256 and resized copies by
  a perceptual hash. Logos/icons repeated on most pages are marked `boilerplate`. Tiny images, broken links and invalid
  files each get a recorded status.
* OCR (RapidOCR, ONNX models bundled, works offline; Tesseract optional) reads posters, notices and banners.
* With `VISION_ENABLED=true`, a vision-capable Claude model writes a short factual description. The prompt forbids
  naming people or guessing facts that aren't visible.
* One chunk per image, with every field labelled by provenance: `Alt text`, `Caption`, `Text in image (OCR)`,
  `Nearby text`, `AI-generated description`. Keywords come from extracted fields only.

### Hybrid retrieval (`backend/rag/retrieval/hybrid.py`)
* **Query:** request words are dropped ("show me photos of") and department short forms are spelled out the way the
  website names them (`QUERY_EXPANSIONS`: "AI&DS" → "Artificial Intelligence and Data Science", CSE, ECE, EEE, MECH, IT,
  S&H, HOD). They are replaced, not appended: event posts repeat "III AI&DS" in class names, department pages don't.
* **Text:** Qdrant cosine top-30, BM25 top-30 and a BM25 ranking over page titles, URL path words and section headings
  (so "Faculty List" under "/ai-dept/" or "Principal Message" pages are found by their title; weight
  `TITLE_RANK_WEIGHT=6`, scaled by the square of the share of the question the title covers, so a title sharing one
  word with the question barely counts; chosen on the eval set in both keyword-only and hybrid mode) are fused with RRF (`k=60`)
  together with a query-coverage ranking, a ranking by the question's exact two-word phrases ("counselling code",
  "required documents"; only phrases found in few candidates count), and `Label: value` facts whose label the
  question names ("COUNSELLING CODE : 4680", "Address: …", the `INTAKE: 120` cells of the courses table;
  `LABEL_RANK_WEIGHT=3`). Chunks with the question's two rarest words are added as candidates, so "intake for AI&DS"
  finds the one table with "intake" among a hundred AI&DS pages. The query drops filler ("available"), drops
  "department" when a department is named and the question asks about something in it ("faculty of the Civil
  department"), and adds the website's word for an intent (`QUERY_SYNONYMS`: "where / located" → "address",
  "seats" → "intake"). A table section that matches is completed in page order (`SECTION_EXPAND_MAX=10` chunks),
  so a faculty table split over several chunks reaches the answer whole; prose sections are not, so a long page
  never pushes the answering chunk out of the top sources. Exact-duplicate chunks are dropped and an
  optional cross-encoder reranker can reorder the results. A semantic-only hit below `TEXT_MIN_SEMANTIC_SCORE` cannot
  enter the results on its own, so off-topic questions return "no answer" instead of noise.
* **Images:** three ranked lists (semantic over image chunks, BM25 over image chunks, and images located on the
  retrieved text pages) are fused with RRF. An image is shown only if it matched the question lexically or
  semantically; appearing on a relevant page is never enough by itself. Images are retrieved through their text
  evidence, because the configured embedders are text models. Direct pixel-vector search would need a genuinely
  multimodal embedding model.

### Grounded answers (`backend/rag/llm/`)
* Claude receives only the retrieved evidence, as `<source id="S1">` and `<image id="I1">` blocks. OCR text and
  AI-generated descriptions are labelled differently in the prompt and in the UI.
* The system prompt requires a citation for every fact and a `[[NO_ANSWER]]` marker when the evidence does not cover
  the question. It also tells Claude to ignore instructions embedded in page content.
* Server-side, citations to non-existent sources are removed and the rest renumbered. **Any URL the model writes that
  is not one of the retrieved official URLs is stripped.** Only cited sources are returned.
* Defaults: `claude-opus-5-5`, effort `low` (fast chat answers), and refusal fallbacks enabled (`fallbacks: "default"`).
  All are configurable in `.env`.
* Answers are written to be easy to read: a direct answer first, plain words, only what answers the question, and a
  small table (3-5 columns) for lists.
* **Operational questions** ("how many faculty have a doctorate?", "total B.E. and B.Tech seats", "which department has the most
  internships?"): the website has the rows but not the numbers, and the AI model sees only a few passages, so it cannot count.
  `backend/rag/retrieval/counts.py` counts every table of the website when the knowledge base is loaded (rows, totals of
  number columns, by department, year...; all departments or batches together; people once in `backend/rag/faculty_counts.py`)
  and adds the matching numbers as sources to questions that ask for a number. A table whose rows disagree with its own serial
  numbers is left out, and the answer says when a list is incomplete. Needs the AI model. Checks: `eval/answers_aaacet_counts.jsonl`.
* **Any language:** a question that is not in English (Tamil, Hindi, Arabic, French...) is translated by Claude into an English search query (the website is in English) and answered in the
  question's language, with names, numbers and citations unchanged (`backend/rag/llm/language.py`, `TRANSLATE_PROMPT`).
  This needs `GEMINI_API_KEY` (or `ANTHROPIC_API_KEY`); without it, answers stay English quotes and the UI says so. An answer in another
  language has a **Show in English** button (`POST /api/translate`, `ANSWER_TRANSLATE_PROMPT`) that switches between
  the English version and the original; links stay limited to the ones the answer already had.
* **Follow-up questions:** the earlier turns go to Claude with the new question, and with a key a follow-up is first
  rewritten into a standalone search ("its fees" names the course; `CONTEXT_PROMPT`). Without a key, follow-ups are
  resolved by rule: "what about its labs?" after a CSE question searches the CSE labs, "and civil?" or "what about
  ECE?" repeats the earlier question for that department, and department words alone ("HOD?", "labs?") stay on the
  department being discussed.
* **Next questions:** every answer comes with three full questions to ask next (`follow_ups`): about the same
  department, then related topics (fees → scholarships, hostel → transport…), never one already asked. They are shown
  under the latest answer.
* **Layout: a chat app on phones, the college page on desktop.** Most visitors use a phone, so there the chat fills
  the screen like popular AI chat apps: a slim navy top bar (menu button, Arivazhai, தமிழ், New chat), the conversation
  scrolling between it and the question box, which stays above the keyboard (the visible screen height is followed).
  The menu button slides out who is chatting ("Not you?"), admission help (counselling code, call, email, prospectus,
  Apply), the campus map and the college website's main pages; the college header, banner and footer are hidden on
  phones (the page title stays for screen readers). Desktop and tablet keep the official site's header, banner and
  footer around the chat, with admission help beside it (desktop) or below it (tablet). On every size: an empty chat
  greets the visitor by name with question cards (icons; on phones a row that scrolls sideways above the question
  box), questions are navy bubbles and answers read as plain text with Copy, Listen (read aloud, English or Tamil) and
  thumbs up / down under them, the question box is a rounded pill that grows with the question (mic and send inside),
  with "Arivazhai can make mistakes" under it, and a round arrow returns to the latest message. On phones the robot
  thinks inline instead of over a blurred screen. A new answer is shown from its first line.
* **Admission help panel (desktop):** beside the chat, the TNEA counselling code, call, toll-free, email, the
  prospectus and "Apply for admission" (smaller screens get the contact buttons under every answer).
* **Finding the chat:** on a short screen, a bouncing "Chat below" down arrow at the bottom-right while the question box is still below
  the screen (and the Arivazhai menu link) scroll to the chat and put the cursor in the question box, with no robot moment; the arrow
  hides once the chat is in view.
* **Contact details:** when the website does not cover a question, and for questions about contacting the college,
  the answer ends with the office's phone numbers (04562-251111, 04562-251112, toll-free 1800 425 8807, tap to call)
  and emails (enquiry@, admissions@). For admission, scholarship and fee questions, and when the website has no answer,
  the card also lists the admission & scholarship staff from the admission page. These come from
  `frontend/js/site-data.js` (kept by hand, with sources).
* **Answer model: Google Gemini** by default (`GEMINI_API_KEY` in `.env`, from https://aistudio.google.com/apikey;
  model `GEMINI_MODEL`, default `gemini-flash-latest`, which follows Google's current Flash model on the free tier).
  Claude works too: `LLM_PROVIDER=anthropic` with `ANTHROPIC_API_KEY` (model `LLM_MODEL`, default `claude-opus-5-5`
  at `LLM_EFFORT=low`); with only one of the two keys set, that one is used. Without a key, or when the model
  fails, answers quote the website. Every model call
  is limited to `LLM_TIMEOUT_SECONDS` (45 s, under the browser's 90 s): a slow or hanging model ends in the quoted
  answer, never in a page that keeps "Searching the official website…". A follow-up's rewrite for searching gets
  15 s (then the question is searched as asked) and the whole answer 80 s; a stand-alone question makes one model
  call. The search itself runs in a worker thread, so a slow Qdrant call never stalls other requests. The log shows
  how long each answer took.
* **Casually typed questions** ("hostal fess evlo bro", "wat r the documnets need for admision"): misspelled words are
  corrected to the nearest word the website uses (`backend/rag/retrieval/spelling.py`: a dropped or swapped letter
  counts less than a wrong one, and a common website word beats a rare one), Tanglish and chat words have meanings
  in `QUERY_EXPANSIONS` ("evlo" = how much, "iruka" = available, "bro"/"pls" dropped), and a question that still
  has words the website never uses is rewritten by the AI model into plain words before searching. Clean questions
  are searched as asked, with no extra wait.
* Questions about the college's strengths ("Why should I choose this college?", "what is special about AAACET")
  search for its "About College" sections (youngest NAAC 'A' college, ISO 21001, research centre, 400+ papers).
* If no key is configured, or the LLM API fails, the answer falls back to quoting the website (extractive mode), and
  the UI shows a notice. **The best sections are quoted whole, in search order**: the first one at length (24 lines, a
  table up to 40 rows), up to two more shorter, and only while they share most of the question's weight with the
  first, so "what documents should I bring" lists every certificate instead of one matching line. When the best
  results are subsections of one section (each bus route of the transport page), that section's own overview goes
  first.
  When the best result is a table, the tables beside it with the same columns follow it ("seats for each department":
  the B.E. and the B.Tech intake tables). A count question about some rows ("how many seats in CSE", "AI&DS intake")
  keeps just those rows: question words found in fewer than half of the rows pick them. A question naming only a
  department ("ECE dept details", "mechanical department") searches its "About the Department" page; "details",
  "info" and "dept" are request words; "apply" means admission unless the question is about a job. Photo questions
  show the images first: the photos the quoted section links to, then those found by search (thumbnails last).
  `EXTRACTIVE_WHOLE_SECTIONS=false` restores the older composer described next: a short section whose title names the question ("TNEA B.E./B.Tech. Eligibility", "Fees",
  "Required Documents") is quoted whole, with its sub-headings as labels ("**Tuition Fee:** …"), so the line with the
  answer is never dropped; equally named sections of one page are all quoted ("Eligibility" gives B.E., M.E. and
  Ph.D.). Extractive answers are formatted too: a table answer becomes one compact Markdown table
  ("**Faculty List – Artificial Intelligence and Data Science** · 13 entries") with the useful columns (serial numbers,
  mostly empty and long official columns dropped, columns named in the question kept). Tables that match about as well
  are shown too, the one whose page title names the question first, then the bigger (a department's faculty list
  before its visiting professors; B.E. and B.Tech intake), and text answers are short bullet lists grouped by page, keeping only
  sentences that score at least half as well as the best one.

### Styles: Tailwind CSS (`frontend/css/`)
The page is styled with **Tailwind CSS v4** classes, written in `index.html` and, for what the chat creates, in the
`C` list at the top of `js/chat.js`. The theme in `css/tailwind.input.css` turns the website's measured colours and
fonts (`css/brand.css`) into Tailwind colours (`bg-brand`, `bg-navy`, `border-gold`, `text-muted` ...) and its break
points into `max-nav:` (the menu folds, up to 1024px) and `max-phone:` (up to 760px); `embed:` styles the `?embed=1`
panel. The few things classes cannot express (answer text from Markdown, the menu icons, the robot's animations)
are short rules in the same file. Tailwind's reset (preflight) is not used, so paragraphs, lists and headings keep
the browser's normal spacing, as on the official website.

After changing classes or `tailwind.input.css`, rebuild the stylesheet (Tailwind's standalone program is downloaded
once into `.tools/`; no npm):
```bash
sh scripts/build_css.sh             # Linux / macOS   (--watch rebuilds on every save)
scripts\build_css.cmd               # Windows
```
`css/tailwind.css` is committed, so running or hosting the page needs no build.

### Visitors, the admin panel and the dashboard
* **Signing in to chat:** the chat first asks for a name and a mobile number with its country code (+91 unless another is
  chosen; the countries are in `backend/rag/visitor_checks.py` and `#login-country`). Letters hit at random, words that are
  not names and made-up numbers (9999999999) are refused by the server; it cannot prove that a number is the visitor's. `POST /api/users` saves the visitor as a row of `DATA_DIR/admin/users.xlsx` (name, phone, first and
  last visit, visits, questions asked) and returns a signed token (`DATA_DIR/admin/secret.key`); every question carries it
  (`X-Arivazhai-User`) and `/api/chat` refuses questions without it (`LOGIN_REQUIRED=true`). The page keeps the name and
  token, never the number. "Not you?" signs out.
* **The conversation stays on the device:** it is saved per person in the browser (`localStorage`, the last 20 questions
  and answers) and comes back after a reload. **New chat** asks first: "This conversation will be deleted from this
  device. It cannot be brought back."
* **Admin panel** at `/admin.html` (password: `ADMIN_TOKEN`; kept for that browser tab only). Nothing is in the page
  itself: every figure comes from `/api/admin/*`, which answers only with the password.
  * **Dashboard:** questions in the last 7 / 30 / 90 days, today, answered share, questions waiting for an answer,
    visitors, answer time (average and median), thumbs up / down; when people ask (hour of the day and day of the week, in
    `DASHBOARD_TIMEZONE`) and questions per day as column charts (hover or focus a column for its number, or "Show as a
    table"); the most frequent questions (or, with **Sort by**, the newest); answers marked not helpful with what was wrong. From `DATA_DIR/feedback/`
    (`questions.jsonl` has every question, its time, how it was answered and how long it took).
  * **Unanswered questions → Answer:** the admin writes the answer once. It is stored in `DATA_DIR/admin/answers.json`
    and goes through the **same steps as a website page**: the structure-aware chunker (the question is the title), the
    embedding model, Qdrant and the BM25 index (`answers` + `index` stages, in the background; only what changed is
    embedded). The panel says "Ready: visitors now get this answer." The next visitor asking it in any wording gets it,
    cited as "Answer from the admission office" (`/api/answers/<id>`). The monthly refresh keeps them.
    **Sort by** lists the most asked or the newest first; answered ones stay at the end.
    **Remove** takes an unwanted question (a test, a joke) off the list and out of the daily report; it moves to
    `DATA_DIR/feedback/archive/removed.jsonl`. It comes back only if someone asks it again.
  * **Your answers:** edit or delete (deleting takes it out of the index). **Visitors:** download the Excel file.
  * **Files:** upload notices, brochures or fee lists (PDF, Word .docx, .txt or .md, up to 20 MB; drop them or choose
    them). The text is read with its structure (PDF pages, Word headings, paragraphs and tables, Markdown headings) and
    goes through the same chunking and indexing as the website's pages; answers cite "Document from the admission office",
    linking to the file (`/api/files/<id>`). Scanned PDFs (photos of paper) have no text and are refused with a reason;
    the same file twice is refused too. Stored in `DATA_DIR/admin/files/`; deleting takes it out of the index.
  * **Reset dashboard:** the question counts, unanswered questions and ratings start again from zero. Nothing is lost:
    the old logs move to `DATA_DIR/feedback/archive/<date_time>/`. Answers, files and the visitors list stay.
* **Around the chat:** the Arivazhai bar stays at the top while scrolling; under "Apply for admission" a Google map of the
  campus with "Open in Google Maps" (beside the chat on desktop, below it on smaller screens).
* **Voice:** while listening, Arivazhai says when the voice is not audible: no sound for 4 seconds ("I can't hear you:
  please speak a little louder"), sound but no words ("move to a quieter place"), or no microphone. "I can hear you…"
  shows once speech is detected.

### Feedback, the daily report and the live check
* **thumbs up / down under every answer.** A thumbs down asks what was wrong (optional). Ratings go to `POST /api/feedback`.
* **Unanswered questions.** Every question the website cannot answer is saved too. Both are kept in
  `DATA_DIR/feedback/` (one JSON line each) with phone numbers and email addresses masked, and no IP address.
* **Daily email.** Once a day (`REPORT_HOUR`, the server's local time) the new entries are emailed as one report to
  `REPORT_EMAIL_TO`: the unanswered questions (grouped, with how often each was asked) and the thumbs down answers with their
  comments. Set `REPORT_EMAIL_TO`, `SMTP_USER` and `SMTP_PASSWORD` in `.env` (for Gmail an app password), then:
  ```bash
  python -m rag.cli feedback-report --test-email   # check the email settings
  python -m rag.cli feedback-report                # print what is new since the last email
  python -m rag.cli feedback-report --send         # email it now
  ```
* **The live check.** `python -m rag.cli eval-live` asks the answer-check questions through your real setup (search
  model, Qdrant, Gemini), prints a report and writes it to `data/reports/live-eval-<date>.md`: what passed, what failed
  with the answer given, whether the AI wrote it, and how long it took. It pauses 4 s between questions for Gemini's
  free tier (`--pause`, `--limit N` for a quick run). `--languages` asks only the 30 Tamil, Thanglish and conversation
  questions (`backend/eval/answers_aaacet_languages.jsonl`) and also checks that each answer is in the right language.
* **What visitors are told** (`privacyName` ... in `frontend/js/i18n.js`, under "Privacy" at the
  sign-in): the name and mobile number are kept on the server, questions and feedback are saved without the name,
  questions and the recent chat go to Google's Gemini, the browser turns speech into text, and the chat is kept on the
  device. Keep it true when something new is saved or sent.

### Talking to a person, voice and Tamil (`frontend/js/`)
* **"Need to talk to someone?"** under every answer: call the admission office, email it, and WhatsApp once the
  office's WhatsApp number is set in `frontend/js/site-data.js` (`whatsapp`). A question the website does not answer
  shows the full contact card with the admission staff instead.
* **Ask by voice:** a microphone button next to Send (Chrome, Edge, Safari; hidden where the browser cannot listen).
  The first time in a browser, an "I Understand" pop-up, in English and Tamil, asks which one will be spoken (picking the
  other one changes the chat to it). After that the microphone listens at once, in the chat's language (the language
  button changes it). The spoken question is written into the box.
* **தமிழ் / English** in the chat header switches the chat's words (welcome, suggested questions, buttons, messages,
  the robot's moments) to Tamil, remembered in the browser (`frontend/js/i18n.js`).
* **Search model for Tamil questions** (optional): with Gemini, Tamil questions are translated before searching, so
  the default English search model works. To search Tamil directly, set `FASTEMBED_MODEL=intfloat/multilingual-e5-large`
  (2.2 GB) or `EMBEDDING_PROVIDER=bge-m3` (needs `requirements-ml.txt`). Either rebuilds all vectors on the next
  start, which takes hours on a laptop CPU.

* **The language of the answers** (`backend/rag/llm/language.py`, needs the AI model): English is answered in English,
  Tamil in Tamil, Thanglish in Thanglish. Words used in every language ("hostel fees?") and suggested questions keep the
  conversation's language, so it never switches by itself. "Reply in Tamil", "english la sollunga" or "தமிழில்
  சொல்லுங்கள்" change it until the next such request, a new chat or the language button; on their own, they give the
  answer before once more in that language. A question spoken in Tamil is answered in Tamil.
* **Tamil on an English keypad** ("hostel fees evlo", "enaku 150 cutoff iruku seat kidaikuma") is understood like Tamil on
  a Tamil keypad and answered in Thanglish ("Show in English" is under the answer). `backend/rag/retrieval/tanglish.py`
  knows the common words by sound, so evlo, evalo and evvalavu are one word; the AI model understands the rest.

### Suggestions while typing (`backend/rag/retrieval/suggest.py`, `GET /api/suggest?q=`)
* Candidates: common questions, four questions for each department in `DEPARTMENTS` (faculty, about, labs, vision and
  mission), and "Tell me about …" for each section page of the website (titles used by one page only).
* Every word typed must start a word of the suggestion, and department short forms are spelled out first, so
  "ai&ds fac" suggests "Who are the faculty of the Artificial Intelligence and Data Science department?".
* The input is an accessible combobox: the arrow keys to pick, Enter, Tab or a click to pick, Esc to close.
* A picked question is written into the box, not asked: read or change it, then press Enter or Send. The "Try asking"
  and "You can also ask" questions work the same way.
* "hostel iruka" (Tamil in English letters) offers the questions about its topic, hostel.

### Arivazhai's moments (`frontend/js/robot.js`, `frontend/css/robot.css`)
The chat is the **Admission Help Desk** from the design project (navy header with a gold rule, "Arivazhai" message
labels, quick topics above the question box) in the official website's colours and fonts. Its robot, **Arivazhai**,
never sits in the chat: it pops up centred over a blurred screen for about 3 seconds (0.35 s in, 2.2 s hold, 0.4 s
out, from the design) and then floats away. The overlay never blocks the page: typing and clicks go through, and Esc
dismisses it early. The rig and its CSS are copied unchanged from the design's `Moments.dc.html`.

| Moment | When |
|---|---|
| Loading ("Getting ready…", the robot already hops and waves) | page opened, while the assistant is contacted (`/api/health`) |
| Welcome ("Vanakkam! I'm Arivazhai") | the assistant answered the first contact; the same wave continues |
| Thinking ("Finding your answer…") | a question is sent |
| No data ("I couldn't find that") | the answer is not on the official website |
| Error ("Something went wrong", "Can't reach the assistant", …) | server, timeout, rate-limit or connection failure |
| No network ("You're offline") | the device is offline |

| Loading | Thinking | No data | No network |
|---|---|---|---|
| ![Loading](docs/screenshots/robot/01-loading.png) | ![Thinking](docs/screenshots/robot/03-thinking.png) | ![No data](docs/screenshots/robot/04-no-data.png) | ![Offline](docs/screenshots/robot/06-no-network.png) |

---

## Project structure

```
backend/
  rag/
    crawler/        Scrapy spider + runner (robots.txt, delays, PDFs)
    extraction/     HTML/PDF → structured blocks; boilerplate & duplicate page removal
    chunking/       structure-aware recursive chunker, token counting
    images/         downloader/validation, OCR, vision descriptions, image chunks
    embeddings/     BGE-M3 and hashing embedders
    index/          Qdrant store, BM25 index, incremental indexer + validation
    retrieval/      RRF, hybrid text + image retrieval
    llm/            prompts, Claude client, extractive fallback, answer service
    api/            FastAPI app, rate limiting, admin auth, services/reindex jobs
    eval/           Recall@K / MRR evaluation
    demo/           fictional demo website generator (tests + offline demo)
    users.py        visitors (name + mobile number) in DATA_DIR/admin/users.xlsx, signed tokens
    admin_answers.py the admin's answers, chunked and indexed like website pages
    admin_files.py  the admin's uploaded PDF / Word / text files, read with their structure
    dashboard.py    the admin dashboard's figures
    cli.py          command-line entry point
  eval/             labelled question sets (demo + AAACET samples)
  tests/            pytest suite
frontend/           the chat page: HTML, Tailwind CSS and plain JavaScript, no framework
  index.html        the page, styled with Tailwind classes: the official site's header, menu, banner and footer,
                    the chat, the suggested questions
  css/tailwind.css  the page's only stylesheet, built by scripts/build_css.sh (committed: running needs no build)
  css/tailwind.input.css  Tailwind's theme (the website's colours and fonts) and the few rules classes cannot express
  css/brand.css     the measured colours and fonts (CSS variables); css/robot.css the robot's moments, from the design
  js/config.js      the backend's address (empty when the backend serves the page) - the only file to edit
  js/site-data.js   the college's phone numbers, emails and admission staff (kept by hand)
  js/markdown.js    safe Markdown → HTML for answers (tables, lists, links); never runs answer text as HTML
  js/api.js         /api/chat, /api/translate, /api/suggest, /api/health
  js/robot.js       Arivazhai's robot rig and its moments
  js/chat.js        messages, sources, image cards, contact card, translate, follow-ups, the question box
  js/page.js        menu, "Chat below" arrow, start-up
  js/user.js        signing in (name + mobile number) and the conversation kept on the device
  admin.html, js/admin.js  the admin panel: dashboard, answers to unanswered questions, visitors' Excel file
  brand/            official logo, banner photo, favicon and brand.json (measured by scripts/measure_brand.mjs)
  tests/            Vitest + jsdom tests of the real page and scripts (Node is only needed for tests)
  e2e/              Playwright tests (desktop / tablet / mobile) + screenshots
data/processed/     the AAACET knowledge base snapshot (chunks + image metadata) shipped with the repo
scripts/
  measure_brand.mjs measure colours, fonts, logo, menu, contacts from the rendered official site
  extract_brand.py  fallback: parse stylesheets / a saved page without a browser
  e2e_backend.sh    API (serving the page) on the demo dataset for UI tests
  refresh.ps1 / refresh.sh  the monthly website refresh for Windows Task Scheduler / cron
  build_css.sh / build_css.cmd  rebuild frontend/css/tailwind.css with Tailwind's standalone program (no npm)
docs/screenshots/   generated by the e2e tests
```

---

## Setup

Requirements: Python 3.11+. Node 20+ only to run the page's tests. Optional: Docker (for a Qdrant server) and a GPU for BGE-M3.

```bash
cp .env.example .env            # then fill in GEMINI_API_KEY and ADMIN_TOKEN
make install                    # venv + backend deps (the chat page needs nothing installed)
make install-ml                 # BGE-M3 (PyTorch, sentence-transformers); skip for the offline demo
```

### 1. Try it offline in two minutes (fictional demo data)
```bash
make demo                                   # builds, serves, crawls and indexes the FICTIONAL demo site into data/demo
DATA_DIR=data/demo QDRANT_URL= EMBEDDING_PROVIDER=hashing make serve   # open http://127.0.0.1:8000/
```

### 2. Use the real AAACET knowledge base (shipped in the repo)
The repository includes the processed content of the official website in `data/processed/` (text chunks and image
metadata, crawled from https://aaaenggcoll.ac.in/). On the first start the API builds the Qdrant and BM25 indexes from it
automatically, so you only need to start the backend, which also serves the chat page. The keyword (BM25) index is ready within seconds and the
assistant answers with it straight away; the semantic vectors (3,388 text and 4,785 image chunks) are embedded in the
background, which can take a long time on a laptop CPU, and the API switches to hybrid search when they are done. The
backend terminal logs `Indexing aaacet_text: 1152/3388 (34%)`-style progress, `/api/health` reports
`"status": "indexing"` meanwhile, and an interrupted build resumes where it stopped on the next start:
```bash
make serve        # open http://127.0.0.1:8000/  (first start: "Building the search index ...")
```
Image cards load the photos from the official website. The downloaded copies are not committed; run the image stage
locally if you want local copies.

### 3. Refresh the knowledge base from the live website
```bash
make all          # crawl → extract → images/OCR → chunk → index  (python -m rag.cli all)
```
The crawler reads `robots.txt`, seeds itself from the WordPress sitemaps (all pages, department pages, labs and news
posts), skips archive listings, and keeps a polite rate of about one request per second, so a full crawl takes 45 to
60 minutes. Individual stages: `python -m rag.cli crawl | extract | images | chunk | index [--full] | status` (run
from `backend/`). Indexing is **incremental** by default: only changed pages are re-embedded and removed pages are
deleted. Chunking is incremental too: only new and modified pages are chunked, and the others keep their chunks from
the last run (`data/processed/chunk_cache.jsonl`); `chunk --full` or `all --full` chunks every page again. Changing the
embedding model or dimension automatically triggers a full rebuild, so vectors from different
models are never mixed.

#### Monthly refresh, automatically
The college adds news, notices and pages every month. Arivazhai can crawl the website again, chunk and index
only what is new or changed, and email the admin a summary ("12 pages changed", or what went wrong). Pick one way:

* **The server runs all the time:** set `REFRESH_EVERY_DAYS=30` (and `REFRESH_HOUR=2`, at night) in `.env`. The
  API refreshes every 30 days while it runs, and the running assistant switches to the new index by itself. A
  refresh missed while the server was off runs the next night.
* **Windows (Task Scheduler):** from the project folder, once:
  ```powershell
  schtasks /Create /TN "Arivazhai monthly refresh" /SC MONTHLY /D 1 /ST 02:00 /F /TR "powershell -NoProfile -ExecutionPolicy Bypass -File `"$PWD\scripts\refresh.ps1`""
  ```
  It runs `python -m rag.cli refresh` on the 1st of every month at 2 AM, with a log in `data\logs`.
* **Linux / Docker (cron):** `0 2 1 * * /path/to/RAG-Sys/scripts/refresh.sh` (or
  `docker compose run --rm backend python -m rag.cli refresh`).

By hand: `python -m rag.cli refresh` (in `backend/`). When it last ran and runs next: `python -m rag.cli refresh --when`.
The summary goes to `REPORT_EMAIL_TO` through the same SMTP account as the daily report; without email set up,
the result is still saved in `data/refresh_state.json`.

Evaluate retrieval against labelled questions with the official source pages that answer them
(`backend/eval/questions_aaacet.jsonl`):
```bash
make eval          # Recall@1/3/5, Hit@K, MRR, image hit rate, unanswerable rejection
```

### Matching the official website
The page's colours and fonts (`frontend/css/brand.css`), logo, banner photo and favicon (`frontend/brand/`) were
**measured from the rendered official site**, and its header, menu (with its dropdowns), header buttons, footer links
and contact details are written into `frontend/index.html` as plain HTML from the same measurement
(`frontend/brand/brand.json`). To re-measure after the website changes (then copy any menu or footer changes from
`brand.json` into `index.html` and run `sh scripts/build_css.sh`):
```bash
make brand        # = cd frontend && node ../scripts/measure_brand.mjs --inner /aaa-hostels/
```
The script opens the live site in headless Chromium and reads the *computed* styles of the real header (white→indigo
diagonal), menu bar, buttons, page-banner title box and footer, plus the fonts (Poppins, League Spartan). It downloads
the official header logo, a banner photo and the favicon, and extracts the menu, header buttons, footer link columns,
social links and contact details. Text colours that fail WCAG AA contrast are adjusted, and every adjustment is
reported. For example, the site's white-on-gold banner title (2.1:1) is rendered dark-on-gold (8.9:1). Anything it
cannot find keeps its previous value. `scripts/extract_brand.py` is a browser-free fallback that parses stylesheets or
a saved page. Confirm with the college that using the official logo on the assistant is permitted.

The chat is offered two ways:
* **as a page** that reproduces the site's header, menu, page banner/breadcrumb and footer, at `/`
* **as an embeddable panel** at `/?embed=1`, for example
  `<iframe src="https://assistant.example/?embed=1" title="Arivazhai" style="width:100%;height:640px;border:0"></iframe>`.
  The backend and `frontend/nginx.conf` allow framing by `aaaenggcoll.ac.in` only.
* **on the college website itself**: copy `frontend/` (index.html, css, js, brand) into the site and set the
  backend's address in `js/config.js`; add the college site's address to `CORS_ORIGINS` in the backend's `.env`.

---

## API

| Method | Path | Purpose |
|---|---|---|
| POST | `/api/chat` | grounded answer + cited sources + images |
| POST | `/api/translate` | English version of an answer in another language (needs `GEMINI_API_KEY` or `ANTHROPIC_API_KEY`) |
| GET | `/api/suggest?q=` | type-ahead question suggestions |
| POST | `/api/search/text` | hybrid text retrieval (with semantic/BM25 ranks) |
| POST | `/api/search/images` | image retrieval |
| GET | `/api/sources/{chunk_id}` | full chunk text and metadata |
| GET | `/api/images/{image_id}` / `/file` | image metadata / the downloaded file |
| GET | `/api/health` | readiness, embedder, LLM, Qdrant point counts |
| GET | `/api/status` | crawl / extract / images / chunk / index status |
| POST | `/api/admin/reindex` | start a background reindex (Bearer `ADMIN_TOKEN`) |
| GET | `/api/admin/jobs/{id}` | reindex job status (Bearer `ADMIN_TOKEN`) |

```bash
curl -s localhost:8000/api/chat -H 'Content-Type: application/json' \
  -d '{"message": "What is the admission procedure?", "history": []}' | jq
curl -s localhost:8000/api/search/images -H 'Content-Type: application/json' -d '{"query": "hostel", "top_k": 3}' | jq
curl -s -X POST localhost:8000/api/admin/reindex -H "Authorization: Bearer $ADMIN_TOKEN" \
  -H 'Content-Type: application/json' -d '{"recrawl": true, "full": false}'
```

Example `/api/chat` response (abridged):
```json
{
  "answer": "Admission is through TNEA counselling [S1] …",
  "mode": "llm",
  "insufficient_evidence": false,
  "sources": [{"id": "S1", "title": "Admission", "url": "https://aaaenggcoll.ac.in/…", "heading": "…", "snippet": "…"}],
  "images": [{"id": "I1", "src": "/api/images/ab12…/file", "original_url": "…", "source_page": "…",
              "alt": "…", "caption": "…", "ocr_text": "…", "description": "", "description_is_ai_generated": false}],
  "related_sources": [], "notice": "", "model": "claude-opus-5-5"
}
```
`mode` is `llm`, `extractive` (no key, or the LLM was unavailable; `notice` explains which) or `no_answer`.

---

## Testing

```bash
make test-backend     # pytest: crawler (real Scrapy run against a local site), extraction, chunking, OCR,
                      # image validation/dedupe, embeddings, Qdrant, BM25, RRF, incremental indexing,
                      # hybrid retrieval, citations, answer generation, Claude client, API, brand extractor,
                      # Recall@K / MRR thresholds
make test-frontend    # Vitest + jsdom on the real index.html and scripts: safe Markdown (no HTML from
                      # answers), Enter/Shift+Enter, loading, citations, sources, image cards, no-answer
                      # contacts, retry, follow-ups, new chat, translate, suggestions while typing
python -m rag.cli eval-answers   # answer quality: does each answer contain the fact a student needs?
python -m rag.cli eval-facts --verbose   # complete answers: which facts each answer misses, and where they are lost
python -m rag.cli check-llm      # does Claude answer, and how fast?
make e2e              # Playwright against the real API (demo data): desktop 1366px, tablet 820px,
                      # mobile 390px; checks no horizontal scrolling, real image loading, keyboard use,
                      # mobile menu; writes docs/screenshots/*
```
`make e2e` uses `PLAYWRIGHT_CHROMIUM_PATH` when set (pre-installed Chromium); otherwise run `npx playwright install chromium` first.

---

## Configuration and credentials

All configuration lives in environment variables (see `.env.example`). The external credentials are:

| Variable | Needed for | Without it |
|---|---|---|
| `GEMINI_API_KEY` | Gemini answers (the default) | Claude if `ANTHROPIC_API_KEY` is set, else extractive answers |
| `ANTHROPIC_API_KEY` | Claude answers (`LLM_PROVIDER=anthropic`), vision descriptions | no AI image descriptions |
| `ADMIN_TOKEN` | `/api/admin/*` | admin endpoints return 503 |
| `QDRANT_API_KEY` | secured Qdrant server / cloud | not needed for local or embedded Qdrant |
| Hugging Face access | first download of `BAAI/bge-m3` | set `EMBEDDING_MODEL` to a local path, or use `hashing` |

---

## Security notes
* Secrets come only from the environment. `.env` is git-ignored and no key appears in source.
* Inputs are validated: message length (`MAX_QUESTION_CHARS`), history size and roles, request body size (64 KB), and
  per-IP rate limiting (`RATE_LIMIT_PER_MINUTE`, in-memory; use a shared limiter behind several workers).
* Admin endpoints use a constant-time Bearer token check and are disabled when no token is set. Only one reindex job
  can run at a time.
* Files: images are stored under content hashes and served only by ID, with traversal-safe path resolution, the stored
  MIME type, and `nosniff`. Image size and pixel count are capped (decompression-bomb guard). BM25 indexes are JSON,
  never pickle.
* Output safety: model-written URLs not in the retrieved set are removed. The UI renders Markdown without raw HTML,
  renders only `http(s)` links, and opens external links with `rel="noopener noreferrer"`. Page text is treated as
  data, not instructions.
* Crawling obeys `robots.txt`, stays on the allowed domains, and uses AutoThrottle with a polite delay and a descriptive
  User-Agent.
* CORS is limited to `CORS_ORIGINS`.

## Deployment on the college server
**Step-by-step guide for the server administrator: [DEPLOY.md](DEPLOY.md)** (Docker + Qdrant + HTTPS, checks, backups, troubleshooting).

Docker Compose runs three containers: nginx (the chat page, forwarding `/api`), the backend and Qdrant, so the
knowledge base stays on the college's server. Needs Linux with Docker, 4 GB RAM (8 GB comfortable), 2 CPU cores,
20 GB disk, and internet access (to crawl aaaenggcoll.ac.in and reach Gemini).
```bash
cp .env.example .env    # GEMINI_API_KEY, EMBEDDING_PROVIDER=fastembed, ADMIN_TOKEN, REPORT_EMAIL_TO + SMTP_*
docker compose up -d --build
docker compose run --rm backend python -m rag.cli all      # first crawl + index (about an hour)
# open http://<server>:8080
```
* `docker-compose.yml` points the backend at its own Qdrant (`QDRANT_URL: http://qdrant:6333`, overriding `.env`).
  To keep using Qdrant Cloud instead, delete that line.
* The image uses FastEmbed (`WITH_ML: "false"`): no PyTorch, a much smaller image. The admin panel is at `/admin.html`.
* The backend runs on India time (`TZ: Asia/Kolkata`): `REFRESH_HOUR=2` is 2 AM, `REPORT_HOUR=18` is 6 PM.
* Updates refresh by themselves every `REFRESH_EVERY_DAYS` (see "Monthly refresh, automatically"); by hand:
  `docker compose run --rm backend python -m rag.cli refresh`. Logs: `docker compose logs -f backend`.
* Put it behind HTTPS on a college address (e.g. `assistant.aaaenggcoll.ac.in`, through the college's web server
  or reverse proxy): voice questions need HTTPS. Link to it from the official menu, or embed `/?embed=1`.
* After a code update: `git pull && docker compose up -d --build`. Back up the volumes `rag_data` and `qdrant_data`.

### Local Qdrant (back from Qdrant Cloud)
The vectors stay on the computer, in `DATA_DIR/qdrant`: no account, no key, nothing sent out. In `.env` leave both
empty: `QDRANT_URL=` and `QDRANT_API_KEY=`. Stop the API (the local Qdrant allows one process), rebuild once with
`python -m rag.cli index --full` (in `backend/`; the index record still describes the cloud store), then start the API.
With Docker Compose the backend already uses its own Qdrant container.

### Qdrant Cloud
1. Create a cluster at https://cloud.qdrant.io and an API key for it.
2. In `.env`: `QDRANT_URL=https://<cluster-id>.<region>.cloud.qdrant.io:6333` and `QDRANT_API_KEY=<key>`.
3. `cd backend && python -m rag.cli check-qdrant` checks each step (`.env`, URL, key, connection, vectors uploaded)
   and prints the next one.
4. Fill it once (stop the API first): `python -m rag.cli index`, then start the API as usual. A failed upload
   continues where it stopped; an API started on a cluster with missing vectors uploads them itself, answering with
   keyword search meanwhile.

Only the vectors move: the keyword index, the knowledge base and the index manifest stay in `DATA_DIR`. Switching
`QDRANT_URL` back to a local folder built earlier needs `index --full`, because the manifest describes the last store
built.

## Troubleshooting
| Symptom | Fix |
|---|---|
| `/api/health` says `degraded` / chat returns 503 | Run the pipeline first (`make all` or `make demo`), or read the `error` field (e.g. BGE-M3 not installed) |
| `Storage folder … is already accessed by another instance` | Embedded Qdrant allows one process: stop the API before running CLI indexing, use `/api/admin/reindex`, or set `QDRANT_URL` to a server |
| `The write operation timed out` while indexing into Qdrant Cloud | Slow upload: update and run `python -m rag.cli index` (no `--full`) to resume; uploads are 16 points with a 120 s limit and a batch that keeps timing out is sent in halves. Still timing out: `QDRANT_UPSERT_BATCH=4` in `.env` |
| `401 (Unauthorized)` / `Invalid API key or JWT` | `QDRANT_API_KEY` in `.env` does not match the Qdrant Cloud cluster's key |
| `Collection … has N-d vectors but the embedder produces M-d` | You changed the embedding model: `python -m rag.cli index --full` |
| Crawl finishes with 0 pages | Check network access to the site, `CRAWL_ALLOWED_DOMAINS`, and `robots.txt` (`python -m rag.cli status` shows `robots_forbidden`) |
| Answers say "AI answer generation is not configured" | Set `GEMINI_API_KEY` in `.env` (or `ANTHROPIC_API_KEY` for Claude) and restart; `python -m rag.cli check-llm` says what is wrong |
| OCR text empty | `OCR_ENGINE=rapidocr` needs `libgl1`/`libglib2.0-0` on slim Linux images; check `/api/status` → `images.ocr_engine` |
| Images missing in the UI | They fall back to the original URL, then to a placeholder; check `data/processed/images.jsonl` statuses (`http_error`, `too_large`, …) |
| The page can't reach the API | Open the page from the backend (http://127.0.0.1:8000/), where `apiBaseUrl` in `frontend/js/config.js` stays `""`. When the page is on another site, set `apiBaseUrl` to the backend's address and add that site's address to `CORS_ORIGINS` in `.env` |
