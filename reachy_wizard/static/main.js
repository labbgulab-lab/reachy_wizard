const $ = (id) => document.getElementById(id);

let state = null;
let gestures = [];
let openSection = null;
let lastRun = null;
let socket = null;
let retry = 500;
let sending = 0;
let shownProblem = null;
const voiceLists = {};

// Talking to the app

class Problem extends Error {
  constructor(message, status) {
    super(message);
    this.status = status;
  }
}

async function call(method, path, body) {
  let reply;
  try {
    reply = await fetch(path, {
      method,
      headers: body === undefined ? {} : { "Content-Type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch {
    throw new Problem("Can't reach the app. Check the Wi-Fi.", 0);
  }
  const data = await reply.json().catch(() => ({}));
  if (reply.ok) return data;
  throw new Problem(data.message || "Something went wrong. Try again.", reply.status);
}

function showProblem(message) {
  $("problem").textContent = message || "";
  $("problem").hidden = !message;
}

async function attempt(action) {
  try {
    showProblem("");
    return await action();
  } catch (error) {
    showProblem(error.message);
  }
}

// Starting and staying connected

async function start() {
  if (!gestures.length) {
    try {
      gestures = await call("GET", "/api/gestures");
      if (!Array.isArray(gestures)) throw new Error("not ready");
    } catch {
      // The page can load a moment before the rest of the app is ready.
      gestures = [];
      setTimeout(start, 1000);
      return;
    }
  }
  $("app").hidden = $("bar").hidden = false;
  connect();
}

function setStatus(on) {
  $("status").textContent = on ? "Connected" : "Not connected";
  $("status").className = `status ${on ? "on" : "off"}`;
}

function connect() {
  if (socket && socket.readyState <= WebSocket.OPEN) return;
  const mine = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws`);
  socket = mine;
  mine.onmessage = (event) => {
    retry = 500;
    setStatus(true);
    state = JSON.parse(event.data);
    render();
  };
  mine.onclose = () => {
    if (socket !== mine) return;
    socket = null;
    setStatus(false);
    setTimeout(start, retry);
    retry = Math.min(retry * 2, 5000);
  };
}

document.addEventListener("visibilitychange", () => {
  if (!document.hidden && !socket && !$("app").hidden) start();
});

// Drawing

function make(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function button(text, className, onClick) {
  const node = make("button", className, text);
  node.type = "button";
  node.addEventListener("click", onClick);
  return node;
}

function fill(select, choices, chosen) {
  select.replaceChildren(...choices.map(([value, label]) => new Option(label, value)));
  if (choices.some(([value]) => value === chosen)) select.value = chosen;
}

function gestureLabel(id) {
  return gestures.find((g) => g.id === id)?.label || "Unknown movement";
}

function allSentences() {
  return state ? state.sections.flatMap((s) => s.sentences) : [];
}

// A button replaced between press and release never gets its click, so wait for the release.
let pressing = false;
let redrawAfterPress = false;

function released() {
  setTimeout(() => {
    pressing = false;
    if (redrawAfterPress) render();
  });
}
addEventListener("pointerdown", () => { pressing = true; }, true);
addEventListener("pointerup", released, true);
addEventListener("pointercancel", released, true);
addEventListener("blur", released);

function render() {
  showNews();
  renderVolume();
  renderShows();
  renderDances();
  renderTalk();
  redrawAfterPress = pressing;
  if (pressing) return;
  const { sections, now } = state;
  if (!sections.some((s) => s.id === openSection)) openSection = sections[0]?.id ?? null;

  const focused = document.activeElement?.dataset?.focus;
  $("tabs").replaceChildren(...sections.map((s) => {
    const tab = button(s.name, "", () => { openSection = s.id; render(); });
    tab.dir = "auto";
    tab.dataset.focus = `tab-${s.id}`;
    tab.setAttribute("aria-pressed", s.id === openSection);
    return tab;
  }));

  let number = 0;
  $("board").replaceChildren(...sections.map((s) => {
    const column = make("section", `column${s.id === openSection ? " open" : ""}`);
    const head = make("div", "column-head");
    const title = make("h2", "", s.name);
    title.dir = "auto";
    const edit = button("Edit section", "plain", () => openSectionDialog(s));
    edit.dataset.focus = `section-${s.id}`;
    head.append(title, edit);
    const list = make("ol");
    for (const x of s.sentences) {
      number += 1;
      list.append(sentenceRow(x, number, now));
    }
    column.append(head, list);
    if (!s.sentences.length) column.append(make("p", "empty", "No sentences yet. Type one above and press Save."));
    return column;
  }));
  if (focused) document.querySelector(`[data-focus="${CSS.escape(focused)}"]`)?.focus({ preventScroll: true });

  fill($("save-to"), sections.map((s) => [s.id, s.name]), openSection);
  $("save").disabled = sending > 0 || !sections.length;
}

// Dances

let dancesDrawn = false;

function renderDances() {
  const groups = [["own", "dances-own"], ["song", "dances-music"], ["dance", "dances-quiet"]];
  if (!dancesDrawn) {
    dancesDrawn = true;
    for (const [kind, where] of groups) {
      const mine = gestures.filter((g) => g.kind === kind);
      $(where).replaceChildren(...mine.map((g) => {
        const one = button(g.label, "", () => attempt(() => call("POST", "/api/dance", { id: g.id })));
        one.dataset.dance = g.id;
        return one;
      }));
      $(`${where}-part`).hidden = !mine.length;
    }
    $("dances").hidden = !gestures.some((g) => groups.some(([kind]) => kind === g.kind));
  }
  const playing = state.now?.id;
  let dancing = false;
  for (const one of $("dances").querySelectorAll("[data-dance]")) {
    const on = one.dataset.dance === playing;
    one.classList.toggle("playing", on);
    one.setAttribute("aria-pressed", on);
    dancing = dancing || on;
  }
  $("dance-stop").hidden = !dancing;
}

$("dance-stop").addEventListener("click", () => attempt(() => call("POST", "/api/dance/stop")));

// Shows

let shownShows = "";

function renderShows() {
  const { shows = [], show } = state;
  $("shows").hidden = !shows.length;
  const drawn = JSON.stringify(shows);
  if (drawn !== shownShows) {
    shownShows = drawn;
    $("show-list").replaceChildren(...shows.map((s) => {
      const one = button(s.name, "", () => attempt(() => call("POST", `/api/shows/${s.id}/start`)));
      one.dir = "auto";
      one.dataset.show = s.id;
      one.dataset.name = s.name;
      return one;
    }));
  }
  for (const one of $("show-list").children) {
    const on = show?.id === one.dataset.show;
    one.classList.toggle("playing", on);
    one.setAttribute("aria-pressed", on);
    one.textContent = on && show.step ? `${one.dataset.name} · ${show.step} of ${show.of}` : one.dataset.name;
  }
  $("show-stop").hidden = !show;
}

// Volume

let settingVolume = false;

function renderVolume() {
  const known = typeof state.volume === "number";
  $("volume-row").hidden = !known;
  // While a finger is on the slider, news from the app must not pull it back.
  if (!known || settingVolume) return;
  $("volume").value = state.volume;
  $("volume-value").textContent = state.volume;
}

$("volume").addEventListener("input", () => {
  settingVolume = true;
  $("volume-value").textContent = $("volume").value;
});

$("volume").addEventListener("change", async () => {
  await attempt(() => call("PUT", "/api/volume", { volume: Number($("volume").value) }));
  settingVolume = false;
  if (state) renderVolume();
});

function showNews() {
  const problem = state.problem && `${state.problem_number} ${state.problem}`;
  if (problem !== shownProblem) {
    shownProblem = problem;
    showProblem(state.problem);
  }
  renderNow(state.now);
}

function sentenceRow(sentence, number, now) {
  const row = make("li", "line");
  const play = button("", `play${now?.id === sentence.id ? " playing" : ""}`, () => playSentence(sentence.id));
  play.dir = "auto";
  play.dataset.focus = `play-${sentence.id}`;
  const words = make("span", "words");
  if (number <= 9) words.append(make("span", "key", number));
  words.append(document.createTextNode(sentence.text));
  const move = make("span", "move", sentence.gestures.length
    ? sentence.gestures.map(gestureLabel).join(", then ") : "Head sway only");
  play.append(words, move);
  const edit = button("Edit", "edit", () => openEditDialog(sentence.id));
  edit.dataset.focus = `edit-${sentence.id}`;
  edit.setAttribute("aria-label", `Edit: ${sentence.text}`);
  row.append(play, edit);
  return row;
}

function renderNow(now) {
  if ((now?.run ?? null) === lastRun) return;
  lastRun = now?.run ?? null;
  const progress = $("progress");
  progress.className = "";
  $("now").textContent = now ? now.text : "Ready";
  if (now?.seconds) {
    void progress.offsetWidth;
    progress.style.animationDuration = `${now.seconds}s`;
    progress.className = "go";
  }
}

// Speaking

let typing = null;
let prepared = "";

$("text").addEventListener("input", () => {
  clearTimeout(typing);
  typing = setTimeout(() => {
    const text = $("text").value.trim();
    if (!text || text === prepared) return;
    prepared = text;
    call("POST", "/api/prepare", { text }).catch(() => { prepared = ""; });
  }, 700);
});

function typedText() {
  const text = $("text").value.trim();
  if (!text) {
    showProblem("Type a sentence first.");
    $("text").focus();
  }
  return text;
}

let saying = 0;

async function say() {
  const text = typedText();
  if (!text) return;
  clearTimeout(typing);
  const mine = ++saying;
  $("say").textContent = "Getting ready…";
  await attempt(() => call("POST", "/api/say", { text }));
  if (mine === saying) $("say").textContent = "Say";
}

async function save() {
  const text = typedText();
  const wide = matchMedia("(min-width: 900px)").matches;
  const section_id = wide ? $("save-to").value : openSection;
  if (!text || !section_id || sending) return;
  clearTimeout(typing);
  sending += 1;
  $("save").disabled = true;
  $("save").textContent = "Saving…";
  const saved = await attempt(() => call("POST", "/api/sentences", { section_id, text }));
  sending -= 1;
  $("save").disabled = false;
  $("save").textContent = "Save";
  // Keep anything typed while this was saving.
  if (saved && $("text").value.trim() === text) $("text").value = prepared = "";
}

function playSentence(id) {
  return attempt(() => call("POST", `/api/play/${id}`));
}

function stop() {
  saying += 1;
  $("say").textContent = "Say";
  return attempt(() => call("POST", "/api/stop"));
}

$("say").addEventListener("click", say);
$("save").addEventListener("click", save);
document.querySelectorAll(".stop").forEach((b) => b.addEventListener("click", stop));
$("save-to").addEventListener("change", () => { openSection = $("save-to").value; render(); });

$("text").addEventListener("keydown", (event) => {
  const wide = matchMedia("(min-width: 900px)").matches;
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing && wide) {
    event.preventDefault();
    say();
  }
});

document.addEventListener("keydown", (event) => {
  if ($("app").hidden) return;
  if (event.key === "Escape") {
    // Escape also closes an open dialog, which the browser does by itself.
    stop();
    return;
  }
  const field = event.target.closest?.("input, textarea, select, dialog");
  if (field || event.ctrlKey || event.metaKey || event.altKey || event.repeat) return;
  if (/^[1-9]$/.test(event.key)) {
    const sentence = allSentences()[Number(event.key) - 1];
    if (sentence) playSentence(sentence.id);
  }
});

// Conversation

const TALK_STATES = {
  listening: "Listening",
  hearing: "Heard something…",
  thinking: "Thinking…",
  speaking: "Speaking",
  dancing: "Dancing",
  paused: "Paused. Reachy is not listening.",
};
let shownPeople = null;
let wantedPerson = null;
let shownTurns = "";
let shownOptions = null;

// Changes what is there instead of replacing it, so a press is never lost.
function renderTalk() {
  const { talk, session, personalities } = state;
  $("open-session").hidden = !session;
  if (session) $("open-session").textContent = session.code ? `Session ${session.code}` : "Session";
  $("talk").hidden = !talk;
  if (!talk) return;

  const people = JSON.stringify(personalities);
  if (people !== shownPeople || wantedPerson) {
    shownPeople = people;
    fill($("talk-who"), personalities.map((p) => [p.id, p.name]),
      wantedPerson || $("talk-who").value || talk.personality);
    wantedPerson = null;
  }
  const on = talk.state !== "off";
  if (on && talk.personality) $("talk-who").value = talk.personality;
  $("talk-who").disabled = on || !personalities.length;
  $("talk-start").hidden = on;
  $("talk-start").disabled = !talk.ready || !personalities.length;
  $("talk-edit").disabled = !personalities.length;
  $("talk-setup").hidden = talk.ready;
  $("talk-live").hidden = !on;
  $("talk-problem").textContent = talk.problem || "";
  if (!on) return;

  $("talk-state").textContent = TALK_STATES[talk.state] || "";
  $("talk-state").className = `talk-state ${talk.state}`;
  $("talk-pause").textContent = talk.state === "paused" ? "Resume" : "Pause";
  $("talk-microphone").checked = talk.microphone;
  $("talk-camera-row").hidden = !talk.can_see;
  $("talk-quick-row").hidden = !talk.can_be_quick;
  $("talk-quick").checked = talk.quick;
  $("talk-follow-row").hidden = !talk.can_follow;
  $("talk-follow").checked = talk.following;
  $("talk-camera").checked = talk.camera;
  const options = JSON.stringify(talk.options);
  if (options !== shownOptions) {
    shownOptions = options;
    $("talk-options").replaceChildren(
      ...talk.options.map((text) => {
        const option = button(text, "", () => tell(text));
        option.dir = "auto";
        return option;
      }),
      button("No answer", "quiet", () => tell(null)));
  }
  const turns = JSON.stringify(talk.turns);
  if (turns === shownTurns) return;
  shownTurns = turns;
  $("talk-turns").replaceChildren(...talk.turns.map((turn) => {
    const item = make("li", turn.who);
    item.append(make("span", "who", turn.who === "reachy" ? "Reachy" : "Heard"),
      document.createTextNode(turn.text));
    item.dir = "auto";
    return item;
  }));
  $("talk-turns").scrollTop = $("talk-turns").scrollHeight;
}

$("talk-start").addEventListener("click", async () => {
  const personality_id = $("talk-who").value;
  if (!personality_id) return;
  $("talk-start").disabled = true;
  $("talk-start").textContent = "Starting…";
  await attempt(() => call("POST", "/api/talk/start", { personality_id }));
  $("talk-start").textContent = "Start conversation";
  $("talk-start").disabled = false;
});
$("talk-pause").addEventListener("click", () =>
  attempt(() => call("POST", `/api/talk/${state.talk.state === "paused" ? "resume" : "pause"}`)));
$("talk-end").addEventListener("click", () => attempt(() => call("POST", "/api/talk/end")));

// Answering for the other person, when the microphone misses what they said.
function tell(text) {
  return attempt(() => call("POST", "/api/talk/heard", text === null ? {} : { text }));
}

$("talk-tell").addEventListener("submit", async (event) => {
  event.preventDefault();
  const text = $("talk-heard").value.trim();
  if (!text) return;
  $("talk-heard").value = "";
  await tell(text);
});
$("talk-microphone").addEventListener("change", () =>
  attempt(() => call("PUT", "/api/talk/microphone", { on: $("talk-microphone").checked })));
$("talk-quick").addEventListener("change", () =>
  attempt(() => call("PUT", "/api/talk/quick", { on: $("talk-quick").checked })));
$("talk-follow").addEventListener("change", () =>
  attempt(() => call("PUT", "/api/talk/follow", { on: $("talk-follow").checked })));
$("talk-camera").addEventListener("change", () =>
  attempt(() => call("PUT", "/api/talk/camera", { on: $("talk-camera").checked })));

// Personalities

let personEditing = null;

function openPersonDialog(person) {
  personEditing = person;
  $("who-title").textContent = person ? "Edit personality" : "New personality";
  $("who-name").value = person?.name || "";
  $("who-instructions").value = person?.instructions || "";
  $("who-opening").value = person?.opening || "";
  const movement = $("who-movement");
  fill(movement, [["", "Automatic"]], "");
  for (const [kind, label] of [["emotion", "Emotions"], ["dance", "Dances"]]) {
    const group = make("optgroup");
    group.label = label;
    group.append(...gestures.filter((g) => g.kind === kind).map((g) => new Option(g.label, g.id)));
    movement.append(group);
  }
  movement.value = person?.movement || "";
  $("who-error").textContent = "";
  $("who-delete").hidden = !person;
  $("who").showModal();
}

$("talk-new").addEventListener("click", () => openPersonDialog(null));
$("talk-edit").addEventListener("click", async () => {
  const id = $("talk-who").value;
  const person = id && await attempt(() => call("GET", `/api/personalities/${id}`));
  if (person) openPersonDialog(person);
});
$("who-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const person = personEditing;
  const fields = {
    name: $("who-name").value,
    instructions: $("who-instructions").value,
    opening: $("who-opening").value,
    movement: $("who-movement").value,
  };
  submit("who-save", "who-error", "Saving…", async () => {
    if (person) await call("PATCH", `/api/personalities/${person.id}`, fields);
    else wantedPerson = (await call("POST", "/api/personalities", fields)).id;
    if (wantedPerson && state.personalities.some((p) => p.id === wantedPerson)) renderTalk();
  });
});
$("who-delete").addEventListener("click", async () => {
  const person = personEditing;
  if (!(await confirmDelete(`Delete the personality "${person.name}"?`))) return;
  submit("who-delete", "who-error", "Deleting…", () => call("DELETE", `/api/personalities/${person.id}`));
});

// The session record

$("open-session").addEventListener("click", () => {
  const { session } = state;
  $("session-now").textContent = session.file
    ? `Now recording to ${session.file}.`
    : "Nothing has been recorded yet. A record starts with the first thing Reachy says.";
  $("session-code").value = "";
  $("session-error").textContent = session.problem || "";
  $("session").showModal();
});
$("session-form").addEventListener("submit", (event) => {
  event.preventDefault();
  submit("session-save", "session-error", "Starting…",
    () => call("POST", "/api/session", { code: $("session-code").value }));
});

// Dialogs

document.querySelectorAll("[data-close]").forEach((b) =>
  b.addEventListener("click", () => b.closest("dialog").close()));

function confirmDelete(question) {
  const dialog = $("confirm");
  $("confirm-text").textContent = question;
  dialog.showModal();
  // The dialog's own "close" event can arrive late, after the next question was asked.
  return new Promise((resolve) => {
    dialog.querySelector("form").onsubmit = (event) => resolve(event.submitter?.value === "yes");
    dialog.oncancel = () => resolve(false);
  });
}

async function submit(buttonId, errorId, busyText, action) {
  const node = $(buttonId);
  const label = node.textContent;
  $(errorId).textContent = "";
  node.disabled = true;
  node.textContent = busyText;
  try {
    await action();
    node.closest("dialog").close();
  } catch (error) {
    $(errorId).textContent = error.message;
  } finally {
    node.disabled = false;
    node.textContent = label;
  }
}

async function voicesFor(service) {
  voiceLists[service] ??= await call("GET", `/api/voices/${encodeURIComponent(service)}`);
  return voiceLists[service];
}

// Editing a sentence

let editing = null;
const AUTO = "auto";
const SWAY = "sway";
const BOTH = "both";

function find(id) {
  for (const section of state.sections) {
    const index = section.sentences.findIndex((s) => s.id === id);
    if (index >= 0) return { section, index, sentence: section.sentences[index] };
  }
  return null;
}

function gestureChoice(sentence) {
  if (!sentence.gesture_locked) return AUTO;
  if (!sentence.gestures.length) return SWAY;
  return sentence.gestures.length > 1 ? BOTH : sentence.gestures[0];
}

async function openEditDialog(id) {
  const place = find(id);
  if (!place) return;
  const { section, sentence } = place;
  editing = sentence;
  $("edit-text").value = sentence.text;
  $("edit-error").textContent = "";

  const select = $("edit-gesture");
  const chosen = sentence.gestures.map(gestureLabel).join(", then ");
  const top = [[AUTO, `Automatic${!sentence.gesture_locked && chosen ? `: ${chosen}` : ""}`], [SWAY, "Head sway only"]];
  if (gestureChoice(sentence) === BOTH) top.push([BOTH, chosen]);
  fill(select, top, gestureChoice(sentence));
  for (const [kind, label] of [["pose", "Poses"], ["emotion", "Emotions"], ["dance", "Dances"]]) {
    const group = make("optgroup");
    group.label = label;
    group.append(...gestures.filter((g) => g.kind === kind).map((g) => new Option(g.label, g.id)));
    select.append(group);
  }
  select.value = gestureChoice(sentence);

  fill($("edit-section"), state.sections.map((s) => [s.id, s.name]), section.id);
  const current = sentence.voice ? JSON.stringify(sentence.voice) : "";
  const voiceSelect = $("edit-voice");
  fill(voiceSelect, [["", "Default voice"], ...(current ? [[current, sentence.voice.voice]] : [])], current);
  updateMoves();
  $("edit").showModal();

  for (const service of state.services) {
    const voices = await voicesFor(service.id).catch(() => []);
    if (editing !== sentence) return;
    const group = make("optgroup");
    group.label = service.label;
    group.append(...voices.map((v) =>
      new Option(v.name, JSON.stringify({ provider: service.id, voice: v.id }))));
    const keep = voiceSelect.value;
    [...voiceSelect.children].filter((o) => o.value === keep && keep
      && [...group.children].some((g) => g.value === keep)).forEach((o) => o.remove());
    voiceSelect.append(group);
    voiceSelect.value = keep;
  }
}

function updateMoves() {
  const place = editing && find(editing.id);
  $("edit-up").disabled = !place || place.index === 0;
  $("edit-down").disabled = !place || place.index === place.section.sentences.length - 1;
}

async function moveSentence(step) {
  const place = find(editing.id);
  if (!place) return;
  try {
    await call("PATCH", `/api/sentences/${editing.id}`, { section_id: place.section.id, index: place.index + step });
    state = await call("GET", "/api/state");
    render();
    updateMoves();
  } catch (error) {
    $("edit-error").textContent = error.message;
  }
}

function chosenGestures() {
  const value = $("edit-gesture").value;
  if (value === AUTO) return editing.gesture_locked ? null : editing.gestures;
  if (value === SWAY) return [];
  return value === BOTH ? editing.gestures : [value];
}

$("edit-up").addEventListener("click", () => moveSentence(-1));
$("edit-down").addEventListener("click", () => moveSentence(1));
$("edit-preview").addEventListener("click", async () => {
  const list = chosenGestures();
  $("edit-error").textContent = "";
  if (!list?.length) {
    $("edit-error").textContent = list ? "There's no movement to preview." : "Save first to choose a movement automatically.";
    return;
  }
  try {
    await call("POST", "/api/preview", { gestures: list });
  } catch (error) {
    $("edit-error").textContent = error.message;
  }
});

$("edit-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const old = editing;
  const changes = {};
  const text = $("edit-text").value.trim();
  if (text !== old.text) changes.text = text;
  const voice = $("edit-voice").value;
  if (voice !== (old.voice ? JSON.stringify(old.voice) : "")) changes.voice = voice ? JSON.parse(voice) : null;
  if ($("edit-gesture").value !== gestureChoice(old)) {
    changes.gestures = $("edit-gesture").value === AUTO ? null : chosenGestures();
  }
  const target = state.sections.find((s) => s.id === $("edit-section").value);
  if (target && find(old.id)?.section.id !== target.id) {
    changes.section_id = target.id;
    changes.index = target.sentences.length;
  }
  if (!Object.keys(changes).length) {
    $("edit").close();
    return;
  }
  submit("edit-save", "edit-error", "Saving…", () => call("PATCH", `/api/sentences/${old.id}`, changes));
});

$("edit-delete").addEventListener("click", async () => {
  const sentence = editing;
  if (!(await confirmDelete(`Delete "${sentence.text}"?`))) return;
  submit("edit-delete", "edit-error", "Deleting…", () => call("DELETE", `/api/sentences/${sentence.id}`));
});
$("edit").addEventListener("close", () => { editing = null; });

// Sections

let sectionEditing = null;

function openSectionDialog(section) {
  sectionEditing = section;
  $("section-title").textContent = section ? "Edit section" : "New section";
  $("section-name").value = section?.name || "";
  $("section-error").textContent = "";
  $("section-moves").hidden = $("section-delete").hidden = !section;
  updateSectionMoves();
  $("section").showModal();
}

function updateSectionMoves() {
  const index = state.sections.findIndex((s) => s.id === sectionEditing?.id);
  $("section-earlier").disabled = index <= 0;
  $("section-later").disabled = index < 0 || index === state.sections.length - 1;
}

async function moveSection(step) {
  const index = state.sections.findIndex((s) => s.id === sectionEditing.id);
  try {
    await call("PATCH", `/api/sections/${sectionEditing.id}`, { index: index + step });
    state = await call("GET", "/api/state");
    render();
    updateSectionMoves();
  } catch (error) {
    $("section-error").textContent = error.message;
  }
}

$("add-section").addEventListener("click", () => openSectionDialog(null));
$("section-earlier").addEventListener("click", () => moveSection(-1));
$("section-later").addEventListener("click", () => moveSection(1));
$("section-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const section = sectionEditing;
  const name = $("section-name").value;
  submit("section-save", "section-error", "Saving…", async () => {
    if (section) await call("PATCH", `/api/sections/${section.id}`, { name });
    else openSection = (await call("POST", "/api/sections", { name })).id;
  });
});
$("section-delete").addEventListener("click", async () => {
  const section = state.sections.find((s) => s.id === sectionEditing.id);
  const count = section?.sentences.length || 0;
  const extra = count ? ` and its ${count} sentence${count === 1 ? "" : "s"}` : "";
  if (!(await confirmDelete(`Delete the section "${section?.name}"${extra}?`))) return;
  submit("section-delete", "section-error", "Deleting…", () => call("DELETE", `/api/sections/${section.id}`));
});

// Default voice

async function showVoices(chosen) {
  const service = $("service").value;
  $("settings-error").textContent = "";
  fill($("voice"), [["", "Loading…"]], "");
  try {
    const voices = await voicesFor(service);
    if (service === $("service").value) fill($("voice"), voices.map((v) => [v.id, v.name]), chosen);
  } catch (error) {
    fill($("voice"), [], "");
    $("settings-error").textContent = error.message;
  }
}

$("open-settings").addEventListener("click", async () => {
  state = (await attempt(() => call("GET", "/api/state"))) || state;
  if (!state) return;
  const ready = state.services.length > 0;
  $("no-keys").hidden = ready;
  $("voice-fields").hidden = $("settings-save").hidden = !ready;
  $("settings-error").textContent = state.keys_problem || "";
  $("settings").showModal();
  if (!ready) return;
  const current = state.settings.voice;
  fill($("service"), state.services.map((s) => [s.id, s.label]), current?.provider);
  showVoices(current?.voice);
});
$("service").addEventListener("change", () => showVoices());

function pickedVoice() {
  return { voice: { provider: $("service").value, voice: $("voice").value } };
}

$("test-voice").addEventListener("click", async () => {
  if (!$("voice").value) return;
  const node = $("test-voice");
  $("settings-error").textContent = "";
  node.disabled = true;
  try {
    await call("POST", "/api/voices/test", pickedVoice());
  } catch (error) {
    $("settings-error").textContent = error.message;
  }
  node.disabled = false;
});
$("settings-form").addEventListener("submit", (event) => {
  event.preventDefault();
  if (!$("voice").value) return;
  submit("settings-save", "settings-error", "Saving…", () => call("PUT", "/api/settings", pickedVoice()));
});

start();
