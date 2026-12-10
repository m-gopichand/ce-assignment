const STORAGE_KEY = "country-agent-thread";
const EXAMPLES = [
  "What is the capital of France?",
  "Tell me about Georgia",
];
const TITLE_LIMIT = 80;

const app = document.querySelector(".app");
const transcript = document.querySelector("#transcript");
const form = document.querySelector("#composer");
const messageBox = document.querySelector("#message");
const sendButton = document.querySelector("#send");
const newChat = document.querySelector("#new-chat");
const statusLine = document.querySelector("#status");
const history = document.querySelector("#history");
const chatTitle = document.querySelector("#chat-title");
const openSidebar = document.querySelector("#open-sidebar");
const closeSidebar = document.querySelector("#close-sidebar");
const backdrop = document.querySelector("#backdrop");
const trashTemplate = document.querySelector("#trash-icon");
const sidebarQuery = window.matchMedia("(max-width: 640px)");

let threadId = null;
let threads = [];
let mode = "empty";
let run = null;
let thinkingNode = null;
let pending = null;
let draftTitle = "";

function isMobile() {
  return sidebarQuery.matches;
}

function busy() {
  return mode === "streaming" || mode === "loading";
}

function storedThreadId() {
  const saved = localStorage.getItem(STORAGE_KEY);
  if (saved) return saved;
  const session = sessionStorage.getItem(STORAGE_KEY);
  if (!session) return null;
  localStorage.setItem(STORAGE_KEY, session);
  sessionStorage.removeItem(STORAGE_KEY);
  return session;
}

function remember(id) {
  threadId = id || null;
  if (threadId) localStorage.setItem(STORAGE_KEY, threadId);
  else localStorage.removeItem(STORAGE_KEY);
  sessionStorage.removeItem(STORAGE_KEY);
}

function clipTitle(text) {
  const collapsed = String(text || "").replace(/\s+/g, " ").trim();
  if (!collapsed) return "";
  if (collapsed.length <= TITLE_LIMIT) return collapsed;
  return `${collapsed.slice(0, TITLE_LIMIT - 1).trimEnd()}…`;
}

function titleFrom(turns) {
  for (const turn of turns || []) {
    if (turn.type === "user" && String(turn.text || "").trim()) return turn.text;
  }
  return "";
}

function setChatTitle(text) {
  chatTitle.textContent = text && text.trim() ? text.trim() : "Countries";
}

function setSidebar(open) {
  if (isMobile()) {
    app.classList.toggle("sidebar-open", open);
    app.classList.remove("sidebar-closed");
    backdrop.hidden = !open;
  } else {
    app.classList.remove("sidebar-open");
    app.classList.toggle("sidebar-closed", !open);
    backdrop.hidden = true;
  }
  openSidebar.setAttribute("aria-expanded", open ? "true" : "false");
  openSidebar.setAttribute("aria-label", open ? "Close sidebar" : "Open sidebar");
}

function sidebarIsOpen() {
  if (isMobile()) return app.classList.contains("sidebar-open");
  return !app.classList.contains("sidebar-closed");
}

function closeSidebarIfMobile() {
  if (isMobile()) setSidebar(false);
}

function setMode(next) {
  mode = next;
  const waiting = busy();
  messageBox.disabled = waiting;
  newChat.disabled = waiting;
  messageBox.placeholder = next === "needs_input"
    ? "Name the country you mean"
    : "Ask about a country";
  const labels = {
    loading: "Restoring this chat",
    streaming: "Working",
    needs_input: "Choose a country",
  };
  statusLine.textContent = labels[next] || "";
  applyControls();
}

function applyControls() {
  const waiting = busy();
  sendButton.disabled = waiting || !messageBox.value.trim();
  history.querySelectorAll("button").forEach((button) => {
    button.disabled = waiting;
  });
}

function pin() {
  transcript.scrollTop = transcript.scrollHeight;
}

function resize() {
  messageBox.style.height = "auto";
  messageBox.style.height = `${Math.min(messageBox.scrollHeight, 144)}px`;
}

function clearPending() {
  pending?.remove();
  pending = null;
}

function dots() {
  const wrap = document.createElement("span");
  wrap.className = "dots";
  wrap.setAttribute("aria-hidden", "true");
  for (let index = 0; index < 3; index += 1) wrap.append(document.createElement("i"));
  return wrap;
}

function showPending() {
  clearPending();
  const holder = document.createElement("div");
  holder.className = "pending-turn";
  holder.append(dots());
  transcript.append(holder);
  pending = holder;
}

function bindExamples(root) {
  root.querySelectorAll(".example").forEach((button) => {
    button.addEventListener("click", () => send(button.textContent));
  });
}

function showEmpty() {
  clearPending();
  transcript.replaceChildren();
  const wrap = document.createElement("div");
  wrap.className = "empty";
  const heading = document.createElement("h2");
  heading.textContent = "What country can I help with?";
  const label = document.createElement("p");
  label.textContent = "Ask about a place. If the name is shared, you’ll be asked to choose.";
  const examples = document.createElement("div");
  examples.className = "examples";
  wrap.append(heading, label, examples);
  for (const example of EXAMPLES) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "example";
    button.textContent = example;
    examples.append(button);
  }
  bindExamples(wrap);
  transcript.append(wrap);
}

function renderUser(text) {
  const row = document.createElement("div");
  row.className = "msg-user";
  const bubble = document.createElement("div");
  bubble.className = "bubble";
  bubble.textContent = text;
  row.append(bubble);
  transcript.append(row);
}

function renderThinking(text, open) {
  const details = thinkingDetails(open);
  details.querySelector("p").textContent = text;
  transcript.append(details);
}

function thinkingDetails(open) {
  const details = document.createElement("details");
  details.className = "thinking";
  details.open = open;
  const summary = document.createElement("summary");
  summary.textContent = "Thinking";
  const body = document.createElement("p");
  body.className = "thinking-body";
  details.append(summary, body);
  return details;
}

function isWordChar(char) {
  return Boolean(char) && /[\p{L}\p{N}_]/u.test(char);
}

function appendInline(parent, source) {
  let index = 0;
  let plain = "";
  const flush = () => {
    if (!plain) return;
    parent.append(document.createTextNode(plain));
    plain = "";
  };
  while (index < source.length) {
    if (source.startsWith("**", index) || source.startsWith("__", index)) {
      const marker = source.slice(index, index + 2);
      const end = source.indexOf(marker, index + 2);
      if (end !== -1) {
        flush();
        const strong = document.createElement("strong");
        appendInline(strong, source.slice(index + 2, end));
        parent.append(strong);
        index = end + 2;
        continue;
      }
    }
    if (source.startsWith("`", index)) {
      const end = source.indexOf("`", index + 1);
      if (end !== -1 && !source.slice(index + 1, end).includes("\n")) {
        flush();
        const code = document.createElement("code");
        code.textContent = source.slice(index + 1, end);
        parent.append(code);
        index = end + 1;
        continue;
      }
    }
    const marker = source[index];
    if ((marker === "*" || marker === "_") && source[index + 1] !== marker) {
      const end = source.indexOf(marker, index + 1);
      const before = source[index - 1];
      const after = source[end + 1];
      const bounded = marker !== "_" || (!isWordChar(before) && !isWordChar(after));
      if (bounded && end > index + 1 && !source.slice(index + 1, end).includes("\n")) {
        flush();
        const em = document.createElement("em");
        appendInline(em, source.slice(index + 1, end));
        parent.append(em);
        index = end + 1;
        continue;
      }
    }
    if (source.startsWith("[", index)) {
      const link = /^\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/.exec(source.slice(index));
      if (link) {
        flush();
        const anchor = document.createElement("a");
        anchor.href = link[2];
        anchor.target = "_blank";
        anchor.rel = "noopener noreferrer";
        appendInline(anchor, link[1]);
        parent.append(anchor);
        index += link[0].length;
        continue;
      }
    }
    plain += source[index];
    index += 1;
  }
  flush();
}

function isBlockStart(line) {
  return (
    line.startsWith("```")
    || /^(#{1,3})\s+\S/.test(line)
    || /^\s*[-*+]\s+\S/.test(line)
    || /^\s*\d+[.)]\s+\S/.test(line)
  );
}

function renderMarkdown(root, source) {
  root.replaceChildren();
  const lines = String(source || "").replace(/\r\n/g, "\n").split("\n");
  let index = 0;
  while (index < lines.length) {
    const line = lines[index];
    if (!line.trim()) {
      index += 1;
      continue;
    }
    if (line.startsWith("```")) {
      const body = [];
      index += 1;
      while (index < lines.length && !lines[index].startsWith("```")) {
        body.push(lines[index]);
        index += 1;
      }
      if (index < lines.length) index += 1;
      const pre = document.createElement("pre");
      const code = document.createElement("code");
      code.textContent = body.join("\n");
      pre.append(code);
      root.append(pre);
      continue;
    }
    const heading = /^(#{1,3})\s+(.+)$/.exec(line);
    if (heading) {
      const title = document.createElement(`h${heading[1].length + 2}`);
      appendInline(title, heading[2]);
      root.append(title);
      index += 1;
      continue;
    }
    if (/^\s*[-*+]\s+\S/.test(line)) {
      const list = document.createElement("ul");
      while (index < lines.length && /^\s*[-*+]\s+\S/.test(lines[index])) {
        const item = document.createElement("li");
        appendInline(item, lines[index].replace(/^\s*[-*+]\s+/, ""));
        list.append(item);
        index += 1;
      }
      root.append(list);
      continue;
    }
    if (/^\s*\d+[.)]\s+\S/.test(line)) {
      const list = document.createElement("ol");
      while (index < lines.length && /^\s*\d+[.)]\s+\S/.test(lines[index])) {
        const item = document.createElement("li");
        appendInline(item, lines[index].replace(/^\s*\d+[.)]\s+/, ""));
        list.append(item);
        index += 1;
      }
      root.append(list);
      continue;
    }
    const paragraph = document.createElement("p");
    let first = true;
    while (index < lines.length && lines[index].trim() && !isBlockStart(lines[index])) {
      if (!first) paragraph.append(document.createElement("br"));
      appendInline(paragraph, lines[index]);
      first = false;
      index += 1;
    }
    root.append(paragraph);
  }
}

function setAnswer(answer, source) {
  answer._source = source;
  renderMarkdown(answer, source);
}

function assistantRow(text) {
  const row = document.createElement("div");
  row.className = "msg-assistant";
  const mark = document.createElement("span");
  mark.className = "mark";
  mark.setAttribute("aria-hidden", "true");
  const answer = document.createElement("div");
  answer.className = "answer";
  setAnswer(answer, text || "");
  row.append(mark, answer);
  return row;
}

function renderTurn(turn) {
  if (turn.type === "user") {
    renderUser(turn.text || "");
    return;
  }
  if (turn.type === "thinking") {
    renderThinking(turn.text || "", false);
    return;
  }
  if (turn.type === "assistant" && turn.text) {
    transcript.append(assistantRow(turn.text));
  }
}

function showQuestion(question) {
  clearPending();
  const block = document.createElement("div");
  block.className = "notice notice-warn clarification";
  const label = document.createElement("p");
  label.className = "notice-label";
  label.textContent = "Choose one";
  const text = document.createElement("p");
  text.textContent = question;
  block.append(label, text);
  transcript.append(block);
}

function showFailure(message) {
  clearPending();
  const block = document.createElement("div");
  block.className = "notice notice-error failure";
  block.setAttribute("role", "alert");
  const text = document.createElement("span");
  text.textContent = message || "The request failed.";
  block.append(text);
  transcript.append(block);
  pin();
}

function renderThread(data) {
  clearPending();
  transcript.replaceChildren();
  const turns = data.turns || [];
  const title = clipTitle(titleFrom(turns));
  if (threadId && title && !threads.some((item) => item.thread_id === threadId)) {
    threads.unshift({
      thread_id: threadId,
      title,
      status: data.status || "complete",
      updated_at: null,
    });
  }
  if (!turns.length && !data.question) {
    showEmpty();
    setChatTitle("Countries");
    setMode("empty");
    renderHistory();
    return;
  }
  for (const turn of turns) renderTurn(turn);
  if (data.question) showQuestion(data.question);
  setChatTitle(title || "Countries");
  setMode(data.status === "needs_input" ? "needs_input" : "ready");
  renderHistory();
  pin();
}

function renderHistory() {
  history.replaceChildren();
  if (!threads.length) {
    const empty = document.createElement("p");
    empty.className = "history-empty";
    empty.textContent = "No chats yet";
    history.append(empty);
    return;
  }
  for (const item of threads) {
    const row = document.createElement("div");
    row.className = "history-row";
    if (item.thread_id === threadId) row.classList.add("active");
    const button = document.createElement("button");
    button.type = "button";
    button.className = "history-item";
    button.textContent = item.title || "New chat";
    button.title = item.title || "New chat";
    if (item.thread_id === threadId) button.setAttribute("aria-current", "page");
    button.addEventListener("click", () => openThread(item.thread_id));
    const remove = document.createElement("button");
    remove.type = "button";
    remove.className = "history-delete";
    remove.setAttribute("aria-label", `Delete ${item.title || "chat"}`);
    remove.append(trashTemplate.content.cloneNode(true));
    remove.addEventListener("click", (event) => {
      event.stopPropagation();
      removeThread(item.thread_id);
    });
    row.append(button, remove);
    history.append(row);
  }
  applyControls();
}

function touchThread(id, fallbackTitle) {
  const existing = threads.find((item) => item.thread_id === id);
  const title = (existing && existing.title) || clipTitle(fallbackTitle) || "New chat";
  const next = {
    thread_id: id,
    title,
    status: existing ? existing.status : "streaming",
    updated_at: existing ? existing.updated_at : null,
  };
  threads = [next, ...threads.filter((item) => item.thread_id !== id)];
  setChatTitle(title);
  renderHistory();
}

async function loadThreads() {
  const response = await fetch("/threads");
  if (!response.ok) throw new Error("Could not load chats.");
  const data = await response.json();
  threads = Array.isArray(data.threads) ? data.threads : [];
  const current = threads.find((item) => item.thread_id === threadId);
  if (current) setChatTitle(current.title);
  renderHistory();
}

function ensureRun() {
  if (!run) {
    const section = document.createElement("section");
    section.className = "run";
    if (pending && pending.parentElement === transcript) {
      transcript.insertBefore(section, pending);
    } else {
      transcript.append(section);
    }
    run = { section };
    thinkingNode = null;
  }
  return run;
}

function addThinking(node, text) {
  if (!text) return;
  const current = ensureRun();
  let details = current.section.querySelector(".thinking");
  if (!details) {
    details = thinkingDetails(true);
    current.section.prepend(details);
  }
  const body = details.querySelector("p");
  if (thinkingNode && thinkingNode !== node && body.textContent) body.textContent += "\n";
  thinkingNode = node || thinkingNode;
  body.textContent += text;
}

function addAnswer(text) {
  if (!text) return;
  clearPending();
  const current = ensureRun();
  let answer = current.section.querySelector(".answer");
  if (!answer) {
    const row = assistantRow("");
    answer = row.querySelector(".answer");
    current.section.append(row);
  }
  setAnswer(answer, `${answer._source || ""}${text}`);
}

function collapseThinking() {
  if (!run) return;
  const details = run.section.querySelector(".thinking");
  if (details) details.open = false;
}

function parseEvent(block) {
  let name = "message";
  const dataLines = [];
  for (const line of block.split("\n")) {
    if (line.startsWith("event:")) name = line.slice(6).trim();
    else if (line.startsWith("data:")) dataLines.push(line.slice(5).trim());
  }
  if (!dataLines.length) return null;
  try {
    return { name, data: JSON.parse(dataLines.join("\n")) };
  } catch {
    return null;
  }
}

function handle(event) {
  const data = event.data || {};
  if (event.name === "thread" && data.thread_id) {
    remember(data.thread_id);
    touchThread(data.thread_id, draftTitle);
    return false;
  }
  if (event.name === "thinking") {
    addThinking(data.node, data.text || "");
    pin();
    return false;
  }
  if (event.name === "tool_call" || event.name === "tool_result" || event.name === "tool_error") {
    return false;
  }
  if (event.name === "text") {
    addAnswer(data.text || "");
    pin();
    return false;
  }
  if (event.name === "interrupt") {
    showQuestion(data.question || "");
    pin();
    return false;
  }
  if (event.name === "done") {
    collapseThinking();
    clearPending();
    setMode(data.status === "needs_input" ? "needs_input" : "ready");
    run = null;
    pin();
    loadThreads().catch(() => {});
    return true;
  }
  if (event.name === "error") {
    showFailure(data.message);
    setMode("ready");
    run = null;
    pin();
    loadThreads().catch(() => {});
    return true;
  }
  return false;
}

async function readStream(body) {
  const reader = body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let finished = false;
  while (!finished) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    const parts = buffer.split("\n\n");
    buffer = parts.pop() || "";
    for (const part of parts) {
      const event = parseEvent(part);
      if (event && handle(event)) finished = true;
    }
  }
  if (!finished && mode === "streaming") {
    clearPending();
    setMode("ready");
  }
}

async function send(text) {
  const value = String(text || "").trim();
  if (!value || busy()) return;
  transcript.querySelector(".empty")?.remove();
  renderUser(value);
  messageBox.value = "";
  resize();
  draftTitle = value;
  if (!threadId) setChatTitle(clipTitle(value));
  run = null;
  setMode("streaming");
  showPending();
  pin();
  closeSidebarIfMobile();
  const payload = { message: value };
  if (threadId) payload.thread_id = threadId;
  try {
    const response = await fetch("/chat", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Accept: "text/event-stream",
      },
      body: JSON.stringify(payload),
    });
    if (!response.ok || !response.body) throw new Error("The request failed.");
    await readStream(response.body);
  } catch (error) {
    showFailure(error.message || "The request failed.");
    setMode(threadId ? "ready" : "empty");
    loadThreads().catch(() => {});
  }
}

async function restore(id) {
  setMode("loading");
  try {
    const response = await fetch(`/threads/${encodeURIComponent(id)}`);
    if (!response.ok) throw new Error("Could not restore this chat.");
    const data = await response.json();
    remember(data.thread_id || id);
    renderThread(data);
  } catch (error) {
    remember(null);
    showEmpty();
    showFailure(error.message || "Could not restore this chat.");
    setChatTitle("Countries");
    setMode("empty");
    renderHistory();
  }
}

async function openThread(id) {
  if (!id || id === threadId || busy()) return;
  closeSidebarIfMobile();
  await restore(id);
}

async function removeThread(id) {
  if (!id || busy()) return;
  let response;
  try {
    response = await fetch(`/threads/${encodeURIComponent(id)}`, { method: "DELETE" });
  } catch {
    statusLine.textContent = "Could not delete this chat.";
    return;
  }
  if (!response.ok) {
    statusLine.textContent = "Could not delete this chat.";
    return;
  }
  const open = threadId === id;
  threads = threads.filter((item) => item.thread_id !== id);
  if (open) startOver();
  else renderHistory();
}

function startOver() {
  if (busy()) return;
  remember(null);
  run = null;
  draftTitle = "";
  messageBox.value = "";
  resize();
  showEmpty();
  setChatTitle("Countries");
  setMode("empty");
  renderHistory();
  closeSidebarIfMobile();
  messageBox.focus();
}

form.addEventListener("submit", (event) => {
  event.preventDefault();
  send(messageBox.value);
});

messageBox.addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey) {
    event.preventDefault();
    form.requestSubmit();
  }
});

messageBox.addEventListener("input", () => {
  resize();
  applyControls();
});

newChat.addEventListener("click", startOver);
openSidebar.addEventListener("click", () => {
  setSidebar(!sidebarIsOpen());
});
closeSidebar.addEventListener("click", () => setSidebar(false));
backdrop.addEventListener("click", () => setSidebar(false));
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && isMobile() && app.classList.contains("sidebar-open")) {
    setSidebar(false);
  }
});
sidebarQuery.addEventListener("change", () => setSidebar(!isMobile()));

async function boot() {
  setSidebar(!isMobile());
  bindExamples(transcript);
  let historyLoaded = false;
  try {
    await loadThreads();
    historyLoaded = true;
  } catch {
    renderHistory();
  }
  const saved = storedThreadId();
  if (saved && (!historyLoaded || threads.some((item) => item.thread_id === saved))) {
    await restore(saved);
    return;
  }
  if (saved) remember(null);
  setMode("empty");
  setChatTitle("Countries");
}

boot();
