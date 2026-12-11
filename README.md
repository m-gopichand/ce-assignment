# Country agent

A chat app that answers questions about countries. LangGraph runs a fixed graph. Facts come from one HTTP lookup. The page and the API are the same FastAPI process.

## Run

Copy `.env.example` to `.env` and set:

- `OPENAI_API_KEY`
- `RC_API_KEY`
- `OPENAI_MODEL`

The example file sets `OPENAI_MODEL` to `gpt-6-luna`. If that variable is unset, the process uses `gpt-4o-mini`.

```bash
uv sync
uv run uvicorn backend.app:app --reload
```

Docker publishes port 8124:

```bash
docker compose up --build
```

Open http://localhost:8124.

From the repo root:

```bash
uv run python -m unittest discover -s tests
```

## How a question moves

```mermaid
flowchart TD
  startNode[START] --> intent
  intent -->|country question| identify
  intent -->|greeting or refusal| endNode[END]
  identify -->|get_country| tools
  identify -->|no tool call| route
  tools --> route
  route -->|lookup found| answer
  route -->|shared name| clarify
  route -->|other miss| answer
  clarify -->|user replies| identify
  answer --> endNode
```

`intent` classifies the latest message as `country`, `social`, or `refuse` and returns that decision as structured output.

A greeting, thanks, goodbye, or a question about the assistant is `social`. Code, math, opinions, people, and general knowledge are `refuse`. Both end the turn with the reply from that step. The refusal says the assistant cannot take the request, then what it can look up. It leaves the off-topic question unanswered, and it leaves earlier country facts out of the reply. Neither path calls the tool. A greeting that also asks about a country is `country` and continues.

`identify` is the field step. It must call `get_country` (`tool_choice="any"`). It does not write the user-facing answer.

`tools` is a `ToolNode` around `get_country`.

`route` follows the tool step. When the latest lookups were all found, it clears any clarification and goes to `answer`. When a lookup missed, a structured call decides whether the failed name is shared by more than one real country. A shared name goes to `clarify`. A single country, a name that is not a country, or a fragment goes to `answer`.

`clarify` calls `interrupt` and pauses the graph. The thread status becomes `needs_input`. The next `POST /chat` on that thread is `Command(resume=...)` with the user's reply, and the graph continues at `identify`.

`answer` writes the reply from the tool JSON already in the message list.

`intent` and `route` use a normal structured-output call. `identify` and `answer` use the same model with low-effort reasoning. Those summaries are what the UI shows as "Thinking". `OPENAI_MODEL` selects the model.

`POST /chat` streams server-sent events: `thread`, `thinking`, `tool_call`, `tool_result`, `tool_error`, `text`, `interrupt`, `error`, and `done`. Headers are `Cache-Control: no-cache` and `X-Accel-Buffering: no`, so a proxy does not buffer the stream.

## The countries API

`get_country` requests:

```text
GET https://api.restcountries.com/countries/v5/names.common/{name}
Authorization: Bearer <RC_API_KEY>
```

The name is passed through `urllib.parse.quote`.

REST Countries v1 through v4, including `https://restcountries.com/v3.1/name/{country}`, are deprecated and no longer served. v5 is the maintained API. It lives on `api.restcountries.com` and requires a key. The key stays on the server. The chat service has no user login.

The list of matches is `data.objects`. The tool keeps one record: common name, official name, capitals, population, currencies (code, name, symbol), languages, region, subregion, and area in km². An empty list returns `{"found": false, "name": "<the name sent>"}`. When several objects come back, the tool keeps the first.

The field set is fixed in code. One payload covers a question like "capital and population of Brazil" in a single call. Flags, borders, timezones, and every other API field stop at the tool. The answer step never sees them, so it cannot add them.

The client retries three times, waits exponentially from 0.5s to 4s, and times out after 30s. It retries HTTP 429, HTTP 5xx, connection errors, timeouts, and a body that is not JSON. Any other 4xx is not retried.

`ToolNode` turns a raised lookup into a tool error. `route` treats a tool result that is not a JSON object as `found: false`. A dead lookup becomes "no information" or a clarification. A missing `RC_API_KEY` takes that same path. The process still starts, `GET /health` stays ok, and the lookup fails when a question needs the API.

## Edge cases

- A blank or whitespace `message` is rejected with 422 before the graph runs. A blank `thread_id` starts a new thread.
- Abbreviations are expanded to the common English name in `identify`, then exact-matched on `names.common`. There is no alias table. A bad expansion is a miss.
- A name shared by more than one country, such as Georgia, is sent once, as written. `identify` is told not to pick one. On a miss, `route` asks only when that failed name is shared by more than one real country, and the question is supposed to name those countries. An empty question falls back to "Which country do you mean?". The thread stays on `needs_input`, and the composer placeholder becomes "Name the country you mean".
- A reply that only matches part of the choice is looked up as the full name from the question. The fragment is not sent. The shared name is not looked up again.
- A miss that is one real country, not a country, or a fragment goes straight to the answer.
- When every lookup missed, the answer is exactly `I don't have information about this.`
- When some lookups hit, the answer uses those records and, for each miss, says there is no information about that country.
- The answer step uses the latest success for each country the user settled on. A later hit replaces an earlier miss.
- Several countries in one question become one `get_country` call each. A follow-up stays on the same thread, so earlier tool results stay in the state.
- `tool_choice="any"` means a country turn has to call the tool. The model cannot skip the lookup and answer from memory. If `identify` still emits no tool call, `route` uses the latest tool call already on the thread. With none, the answer step is held to the same "no information" line.
- Missing fields stay missing. `population` and `area_km2` are null when the payload omits them. Capitals, currencies, and languages become empty lists when those arrays are missing. Entries that are not objects are dropped, and capitals or languages without a name are dropped. The answer prompt forbids facts that are not in the results. There is no extra branch for null fields.
- Text written inside `identify`, and the route decision, are kept off the answer stream. The user sees thinking from `identify` and `answer`, then the tool events, then the answer text. `done` is `complete` or `needs_input`. A model or graph exception emits `error` and the stream stops there.
- `GET /threads/{id}` for an unknown id returns `status: empty`. A paused thread includes the question and has no invented assistant turn. A tool error is a lookup error, separate from the answer.
- `GET /threads` drops duplicate checkpoint rows, drops threads with no user text, collapses whitespace in the title, cuts a title at 80 characters, and sorts by checkpoint time, newest first. `DELETE /threads/{id}` returns 204. Thread routes return 503 while the graph is not up.
- The page restores the last thread from `localStorage`. Answers are built as DOM nodes from a small markdown subset, and a link has to be `http` or `https`. The transcript shows the question, the thinking summary, and the answer. `GET /threads/{id}` still includes the lookup payload.

## Tradeoffs

- The checkpointer is an `InMemorySaver`, passed into `build_graph`. Threads and a paused clarification last for the life of the process. A restart clears them. Compose runs one uvicorn process, so workers do not share memory. The app has no database. Durable chats mean passing a different saver. The graph already takes one as an argument.
- Disambiguation is not a candidate list from the API. An exact `names.common` lookup either returns a country or it does not. The clarification question is written by the route model from the failed name. The numbers in the final answer still come from a later successful lookup.
- The tool reads only `objects[0]`. A body with several objects is treated as one country. `route` asks only when `found` is false, so that body would not pause for a choice.
- The agent can compare countries the user named, because both payloads are on the thread. It cannot rank or filter the world. The tool has no list endpoint.
- `tool_choice="any"` calls the API again on a later turn about a country already stored on the thread. The answer stays tied to a fresh payload. The cost is latency and quota.
- There is no per-client quota, and CORS allows every origin. The page is served by this process. Anyone who can reach the port can spend the OpenAI quota and the REST Countries quota. Put it on a private network, or in front of one user.
- The image runs as uid 1000, installs from `uv.lock` with `uv sync --frozen --no-dev`, and the compose healthcheck calls `GET /health`.

## Limits

Lookups use English common names. A question that needs every country has no data path. Clarification text is written by the model. Chats end when the process exits. A model that rejects the reasoning parameter fails `identify` and `answer`, and the stream returns that error. `RC_API_KEY` is required when a lookup runs, not at process start.
