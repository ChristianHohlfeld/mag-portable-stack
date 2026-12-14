// llama-server client. Every call goes through the audit gateway (which picks
// the bot's server by model ID) or, without a gateway, straight to the port.
// One slot per server: slot 0 holds exactly this bot's conversation.
#pragma once
#include "http.hpp"

namespace mag::llm {

struct Backend {
  std::string bot;     // stable bot ID, also used for audited routing
  int port = 0;        // llama-server port, used when there is no gateway
  std::string gateway; // e.g. http://127.0.0.1:8080, empty = direct
  std::string url(const std::string &path) const {
    return (gateway.empty() ? "http://127.0.0.1:" + std::to_string(port) : gateway) + path;
  }
  http::Headers headers() const {
    http::Headers h;
    if (!gateway.empty()) {
      h.push_back({"X-Mag-Model", bot});
      h.push_back({"X-Mag-Bot", bot});
    }
    return h;
  }
};

struct ToolCall {
  std::string id, name, arguments; // arguments: a JSON object as text ("{}" when the model's were beyond repair)
  bool valid = true;               // false: what the model wrote as arguments was no JSON object
};

struct ChatResult {
  std::string content, reasoning, finish, error;
  // Reasoning and content as the server sent them, before Clean drops tool-call
  // markup. The chat never sees this; the room may rescue one real call from it.
  std::string raw;
  std::vector<ToolCall> calls;
  bool cancelled = false;
  // Why the room ended the generation itself: "repeat" (the answer ran in
  // circles and is cut to its first round), "thinking" (the thoughts did) or
  // "call" (a tool call ran away into raw model markup).
  std::string guard;
  long prompt_tokens = 0, completion_tokens = 0, cached_tokens = 0;
  double prompt_ms = 0, gen_ms = 0, tps = 0;
  int64_t first_token_ms = 0; // wall time until the first generated token
  bool ok() const { return error.empty() && !cancelled; }
};

struct ChatCallbacks {
  std::function<void(const std::string &)> on_content, on_reasoning;
  std::function<void(int index, const std::string &name)> on_tool_start;
  std::function<void(long processed, long total, long cached)> on_progress;
  std::function<void(long generated)> on_tokens;
};

// ---- what a model wrote, made fit for the chat ------------------------------
// Control tokens of the two model families (Gemma 4, gpt-oss). The server
// reads them and hands on text, thoughts and tool calls. They reach the room
// raw when its parser gives up, when a tool call runs away (see `chat`), or
// inside an error that quotes what the model wrote. None of them is ever text
// for the chat.
inline const std::vector<std::string> &control_tags() {
  static const std::vector<std::string> tags = {
      "<|channel>", "<channel|>", "<|tool_call>", "<tool_call|>", "<|tool_response>", "<tool_response|>", "<|turn>", "<turn|>",
      "<|\"|>", "<start_of_turn>", "<end_of_turn>", "<bos>", "<eos>",
      "<|start|>", "<|end|>", "<|message|>", "<|channel|>", "<|constrain|>", "<|return|>", "<|call|>"};
  return tags;
}
// Where the first control tag stands in a text, at or after `from`.
inline size_t find_tag(const std::string &text, size_t from = 0) {
  for (size_t at = text.find('<', from); at != std::string::npos; at = text.find('<', at + 1))
    for (auto &tag : control_tags())
      if (text.compare(at, tag.size(), tag) == 0) return at;
  return std::string::npos;
}

// What went wrong, for the chat: one short line. A server's error can quote
// everything a model wrote, markup and all, with its line ends spelled out.
inline std::string short_error(std::string text) {
  if (text.find("Failed to parse tool call arguments") != std::string::npos)
    return "Ein Werkzeugaufruf im Verlauf war nicht lesbar; der Modell-Server hat die Anfrage abgelehnt.";
  const size_t tag = find_tag(text);
  if (tag != std::string::npos) text.erase(tag);
  replace_all(text, "\\n", " ");
  for (char &c : text)
    if (c == '\n' || c == '\r' || c == '\t') c = ' ';
  while (text.find("  ") != std::string::npos) replace_all(text, "  ", " ");
  return clip(trim(text), 240, "…");
}

// Takes a model's content as it streams and tells text from thinking. Raw
// channel markup is read for what it means: Gemma's <|channel>thought …
// <channel|> and gpt-oss's <|channel|>analysis<|message|> … <|end|> are
// thoughts, and so is <thought>, <think> or <thinking>, closed or not (a
// partial "<thought" that is still arriving is held, never shown). A raw
// tool call and a turn the model made up for somebody else are dropped,
// every other tag just disappears. A line that is an English step plan
// ("Step 1: …") is the same kind of note: the step card already shows the
// action, so the line is not text. Inside code (a fenced block, an inline
// span) nothing is markup: a bot may well explain a prompt format.
class Clean {
public:
  void feed(const std::string &delta, std::string &text, std::string &thought) {
    pend_ += delta;
    size_t i = 0;
    while (i < pend_.size()) {
      const size_t lt = pend_.find('<', i);
      if (mode_ == HEAD && kind_ != 'h') {
        // Gemma: the name of a channel or the role of a turn, up to the end of its line.
        const size_t nl = pend_.find('\n', i), end = std::min(nl, lt);
        head_ += pend_.substr(i, end == std::string::npos ? std::string::npos : end - i);
        if (end == std::string::npos && head_.size() < 40) { i = pend_.size(); break; }
        open(false);
        i = end == std::string::npos ? pend_.size() : end + (end == nl ? 1 : 0);
        continue;
      }
      put(pend_.substr(i, lt == std::string::npos ? std::string::npos : lt - i), text, thought);
      if (lt == std::string::npos) { i = pend_.size(); break; }
      std::string tag;
      bool partial = false;
      if (mode_ != TEXT || !code())
        for (auto &t : control_tags()) {
          if (pend_.compare(lt, t.size(), t) == 0) { tag = t; break; }
          if (pend_.size() - lt < t.size() && t.compare(0, pend_.size() - lt, pend_, lt, std::string::npos) == 0) partial = true;
        }
      size_t took = 0;
      const int th = tag.empty() && (mode_ != TEXT || !code()) ? thought_at(pend_, lt, took) : 0;
      if (tag.empty() && (partial || th == 1)) { pend_.erase(0, lt); return; } // the rest of the tag is still to come
      if (!tag.empty()) {
        i = lt + tag.size();
        take(tag, text, thought);
        continue;
      }
      if (th == 2 || th == 3) {
        if (mode_ == TEXT) spill(text); // a plan held on this line ends before the thought
        mode_ = th == 2 ? THOUGHT : TEXT;
        i = lt + took;
        continue;
      }
      put("<", text, thought);
      i = lt + 1;
    }
    pend_.clear();
  }
  // The stream is over. The beginning of a tag that never arrived is no text.
  // An unclosed analysis channel and a step plan held back for its newline
  // are not text either.
  void flush(std::string &text, std::string &thought) {
    const std::string rest = pend_;
    pend_.clear();
    if (mode_ == HEAD) {
      if (lower(head_).find("analysis") != std::string::npos) thought += head_;
      head_.clear();
    } else if (rest.size() < 2) put(rest, text, thought);
    if (mode_ == TEXT) spill(text);
    else line_.clear();
  }

private:
  enum Mode { TEXT, THOUGHT, DROP, HEAD } mode_ = TEXT;
  char kind_ = 0; // of a head: 'c' Gemma channel, 't' turn role, 'h' gpt-oss message header
  std::string pend_, head_, line_; // line_: the text line still arriving, so a step plan can be dropped whole
  bool fence_ = false, inline_ = false; // the text is inside a code block / an inline code span
  size_t ticks_ = 0;                    // backticks in a row, so far

  // Is the text inside code right now? Backticks that just arrived count already.
  bool code() const {
    const bool fence = ticks_ >= 3 ? !fence_ : fence_;
    return fence || (ticks_ > 0 && ticks_ < 3 ? !inline_ : inline_);
  }

  // 0 not a thought tag, 1 still arriving, 2 opens a thought, 3 closes one.
  // "<thought" counts once it cannot be a longer word, even without its ">".
  static int thought_at(const std::string &s, size_t at, size_t &take) {
    auto word = [&](const char *p, bool closing) -> int {
      size_t i = 0;
      const std::string pref = closing ? std::string("</") + p : std::string("<") + p;
      for (; i < pref.size(); ++i) {
        if (at + i >= s.size()) return 1;
        if (tolower((unsigned char)s[at + i]) != pref[i]) return 0;
      }
      if (at + i >= s.size()) return 1;
      const unsigned char c = (unsigned char)s[at + i];
      if (c == '>') { take = i + 1; return closing ? 3 : 2; }
      if (std::isalpha(c)) return 0;
      take = i;
      return closing ? 3 : 2;
    };
    for (const char *p : {"thinking", "thought", "think"}) {
      if (int c = word(p, true)) return c;
      if (int c = word(p, false)) return c;
    }
    return 0;
  }
  // A line of the model's own plan: "Step 1: Type search term…". The step card shows the action.
  static bool step_plan(std::string line) {
    while (!line.empty() && (line.back() == '\n' || line.back() == '\r')) line.pop_back();
    line = trim(line);
    const std::string low = lower(line);
    if (low.size() < 6 || low.compare(0, 4, "step") != 0) return false;
    size_t j = 4;
    while (j < low.size() && (low[j] == ' ' || low[j] == '\t')) ++j;
    if (j >= low.size() || !isdigit((unsigned char)low[j])) return false;
    while (j < low.size() && isdigit((unsigned char)low[j])) ++j;
    while (j < low.size() && (low[j] == ' ' || low[j] == '\t')) ++j;
    return j < low.size() && low[j] == ':';
  }
  // The line so far could still become "Step N:". "Steht" and "Steps" cannot.
  static bool maybe_step(const std::string &line) {
    size_t i = 0;
    while (i < line.size() && (line[i] == ' ' || line[i] == '\t')) ++i;
    if (i == line.size()) return false;
    const std::string low = lower(line.substr(i));
    size_t k = 0;
    while (k < low.size() && k < 4 && low[k] == "step"[k]) ++k;
    if (k < 4) return k == low.size();
    size_t j = 4;
    if (j < low.size() && low[j] != ' ' && low[j] != '\t') return false;
    while (j < low.size() && (low[j] == ' ' || low[j] == '\t')) ++j;
    if (j == low.size()) return true;
    if (!isdigit((unsigned char)low[j])) return false;
    while (j < low.size() && isdigit((unsigned char)low[j])) ++j;
    while (j < low.size() && (low[j] == ' ' || low[j] == '\t')) ++j;
    if (j == low.size()) return true;
    return low[j] == ':';
  }
  void spill(std::string &text) {
    if (!step_plan(line_)) text += line_;
    line_.clear();
  }
  void put(const std::string &piece, std::string &text, std::string &thought) {
    if (mode_ == HEAD) head_ += piece; // gpt-oss: channel and recipient of the message that follows
    else if (mode_ == THOUGHT) thought += piece;
    else if (mode_ == TEXT) {
      for (const unsigned char c : piece) {
        const bool in_code = fence_ || inline_;
        if (c == '`') ++ticks_;
        else {
          if (ticks_ >= 3) fence_ = !fence_;
          else if (ticks_ > 0 && !fence_) inline_ = !inline_;
          ticks_ = 0;
          if (c == '\n') inline_ = false;
        }
        line_ += (char)c;
        if (c == '\n') {
          if (!in_code && step_plan(line_)) line_.clear();
          else spill(text);
        } else if (in_code || fence_ || inline_ || !maybe_step(line_)) spill(text);
      }
    }
  }
  // The head is complete: what follows it?
  void open(bool message) {
    const std::string head = trim(head_);
    head_.clear();
    if (kind_ == 'c') mode_ = THOUGHT;                                  // "thought"; no other channel is known
    else if (kind_ == 't') mode_ = starts_with(head, "model") || starts_with(head, "assistant") ? TEXT : DROP;
    else if (!message) mode_ = TEXT;
    else if (head.find("to=") != std::string::npos) mode_ = DROP;      // a raw tool call
    else mode_ = head.find("analysis") != std::string::npos ? THOUGHT : TEXT;
  }
  void take(const std::string &tag, std::string &text, std::string &thought) {
    if (mode_ == HEAD) { // gpt-oss, inside a header
      if (tag == "<|message|>") return open(true);
      if (tag == "<|channel|>" || tag == "<|constrain|>") { head_ += " "; return; }
      open(false);
    }
    if (tag == "<|channel>") { mode_ = HEAD; kind_ = 'c'; }
    else if (tag == "<|turn>" || tag == "<start_of_turn>") { mode_ = HEAD; kind_ = 't'; }
    else if (tag == "<|start|>" || tag == "<|channel|>") { mode_ = HEAD; kind_ = 'h'; }
    else if (tag == "<|tool_call>" || tag == "<|tool_response>") mode_ = DROP;
    else if (tag == "<|\"|>") put("\"", text, thought);
    else if (tag != "<|constrain|>" && tag != "<bos>" && tag != "<eos>") mode_ = TEXT; // a closing tag ends what it closed
  }
};

// A model's thoughts as text for the chat. Gemma thinks in an indented
// outline: every line a sub-item, the headings left out, the first line
// already stripped of its indent by the server, and now and then an item
// with nothing behind its bullet. Rendered as it comes that is a list inside
// a list with empty entries. The indent all lines share goes, an item
// without words goes, and so do runs of empty lines.
inline std::string tidy_thoughts(const std::string &raw) {
  std::vector<std::string> lines;
  std::istringstream in(raw);
  for (std::string line; std::getline(in, line);) {
    while (!line.empty() && (line.back() == ' ' || line.back() == '\t' || line.back() == '\r')) line.pop_back();
    lines.push_back(line);
  }
  auto indent = [](const std::string &line) { return line.find_first_not_of(' '); };
  // What all lines but the first are indented by; the first has lost its own.
  size_t shared = std::string::npos, first = std::string::npos;
  for (size_t i = 0; i < lines.size(); ++i) {
    if (lines[i].empty()) continue;
    if (first == std::string::npos) first = i;
    else shared = std::min(shared, indent(lines[i]));
  }
  if (shared == std::string::npos) shared = 0;
  std::string out;
  size_t blank = 0;
  for (size_t i = 0; i < lines.size(); ++i) {
    std::string line = lines[i].empty() ? "" : lines[i].substr(std::min(shared, indent(lines[i])));
    // A bullet or a number with nothing behind it.
    const std::string bare = trim(line);
    const bool marker = bare == "*" || bare == "-" || bare == "+" || bare == "•" || bare == "–" ||
                        (bare.size() >= 2 && bare.size() <= 4 && (bare.back() == '.' || bare.back() == ')') &&
                         bare.find_first_not_of("0123456789") == bare.size() - 1);
    if (marker) continue;
    blank = line.empty() ? blank + 1 : 0;
    if (blank > 1 || (line.empty() && out.empty())) continue;
    out += line + "\n";
  }
  return trim(out);
}

// Where a text starts to run in circles, or npos. A model that lost its way
// writes the same passage again and again until its tokens run out. Prose
// does not say a long passage three times in a row, or a sentence four
// times; code and the arguments of a tool call may repeat themselves (a grid
// of equal cells, a list of equal actions), so they must be far over the top
// before they count (`strict`). The text is to be cut at the returned
// length: what came before the circles, and one round.
inline size_t circles(const std::string &s, bool strict) {
  const size_t n = s.size(), probe = 32, npos = std::string::npos;
  if (n < 180) return npos;
  // Never in the middle of a character.
  auto whole = [&](size_t keep) {
    while (keep < n && ((unsigned char)s[keep] & 0xC0) == 0x80) ++keep;
    return keep;
  };
  // The distance to where the end of the text stood before is the length of
  // a round; the circle began where the text first repeats at that distance.
  const size_t before = s.rfind(s.substr(n - probe), n - probe - 1);
  if (before != npos) {
    const size_t p = n - probe - before;
    size_t start = n - p;
    while (start > 0 && s[start - 1] == s[start - 1 + p]) --start;
    const size_t run = n - start;
    const bool loop = strict ? run >= 8 * p && run >= 6000 : run >= 3 * p && (p >= 150 || run >= 2000 || (p >= 60 && run >= 4 * p));
    if (loop) return whole(start + p);
  }
  if (strict || n < 480) return npos;
  // The same long passage for the fourth time, whatever stood between: circles with a little variation.
  const std::string passage = s.substr(n - 120);
  size_t first = npos, seen = 0;
  for (size_t at = s.find(passage); at != npos; at = s.find(passage, at + passage.size())) {
    if (first == npos) first = at;
    ++seen;
  }
  return seen >= 4 ? whole(first + passage.size()) : npos;
}
// Inside a code block that is still open, the text is code: equal lines are normal there.
inline bool in_code(const std::string &s) {
  size_t fences = 0;
  for (size_t at = s.find("```"); at != std::string::npos; at = s.find("```", at + 3)) ++fences;
  return fences % 2 == 1;
}

// The arguments of a tool call as a JSON object. A call that ran away
// carries, behind what was meant, the model's raw markup and whatever it
// wrote after it: that is cut off, and a string the model closed with a plain
// quote where its own quote token belonged (the server then escapes the
// quote and reads on) is closed. What is no JSON object after that is "{}",
// and the call is marked: such arguments must never enter a prompt log, the
// server refuses every later request that contains them.
inline void mend(ToolCall &call) {
  std::string text = call.arguments;
  const size_t tag = find_tag(text);
  if (tag != std::string::npos) text.erase(tag);
  text = trim(text);
  if (text.empty()) text = "{}";
  if (jparse(text).isObj()) { call.arguments = text; return; }
  // …\"} : the escaped quote was the end of the string, and only closers follow it.
  const size_t quote = text.rfind("\\\"");
  if (quote != std::string::npos && text.find_first_not_of("}] \n\t", quote + 2) == std::string::npos) {
    std::string closed = text;
    closed.erase(quote, 1);
    if (jparse(closed).isObj()) { call.arguments = closed; return; }
  }
  call.arguments = "{}";
  call.valid = false;
}

inline std::string error_text(const http::ClientResult &r) {
  if (!r.error.empty()) return r.error;
  Val v = jparse(r.body);
  if (const Val *e = v.find("error")) {
    if (e->type == Val::STR) return e->str;
    const std::string m = jstr(*e, "message");
    if (!m.empty()) return m;
  }
  return "HTTP " + std::to_string(r.status);
}

inline Val model_status(const Backend &be) {
  const Val status = read_json(env("MAG_MODELS_STATUS", "/run/mag-models/status.json"));
  const Val *bots = status.find("bots");
  const Val *entry = bots && bots->isObj() ? bots->find(be.bot) : nullptr;
  return entry && entry->isObj() ? *entry : Val();
}

// Mistral Small 4's Jinja chat template requires alternating user/assistant
// messages (tool calls/results are the exception). The MAG room deliberately
// has an append-only wire log with extra local user cues, so adapt the outgoing
// request only. Never rewrite persisted chat history or change other models.
inline bool is_mistral_small4(const Val &entry) {
  const std::string file = lower(jstr(entry, "file"));
  const std::string label = lower(jstr(entry, "label"));
  return file.find("mistral-small-4") != std::string::npos ||
         label.find("mistral small 4") != std::string::npos ||
         label.find("mistral-small-4") != std::string::npos;
}

inline Val mistral_content_parts(const Val &content) {
  if (content.isArr()) return content;
  Val parts = Val::array(), item = Val::object();
  item["type"] = "text";
  item["text"] = content.type == Val::STR ? content.asStr() : mj::dump(content);
  parts.push(item);
  return parts;
}

inline void mistral_append_user_content(Val &first, const Val &next) {
  Val &dst = first["content"];
  const Val *src = next.find("content");
  if (!src) return;
  if (dst.type == Val::STR && src->type == Val::STR) {
    dst = dst.asStr() + "\n\n" + src->asStr();
  } else {
    Val combined = mistral_content_parts(dst);
    if (!combined.asArr().empty()) {
      Val sep = Val::object();
      sep["type"] = "text";
      sep["text"] = "\n\n";
      combined.push(sep);
    }
    const Val parts = mistral_content_parts(*src);
    for (const Val &part : parts.asArr()) combined.push(part);
    dst = combined;
  }
}

inline void prepare_mistral_request(Val &body) {
  Val &kw = body["chat_template_kwargs"];
  kw["reasoning_effort"] = jbool(kw, "enable_thinking", false) ? "high" : "none";
  const Val *original = body.find("messages");
  if (!original || !original->isArr()) return;
  Val normalized = Val::array();
  // Mistral's *filtered* role check skips assistant tool-call messages
  // and tool results. Merely joining physically adjacent user messages
  // misses user -> assistant(tool_calls) -> tool -> user, which occurs on
  // every autonomous follow-up cue after a tool result.
  std::string expected = "user";
  const auto conversational = [](const Val &msg) {
    const std::string role = jstr(msg, "role");
    const Val *calls = msg.find("tool_calls");
    return role == "user" ||
           (role == "assistant" && (!calls || !calls->isArr() || calls->asArr().empty()));
  };
  for (const Val &msg : original->asArr()) {
    if (!conversational(msg)) {
      normalized.push(msg); // preserve actual tool calls and results in order
      continue;
    }
    const std::string role = jstr(msg, "role");
    if (role != expected) {
      if (!normalized.asArr().empty() && conversational(normalized.asArr().back()) &&
          jstr(normalized.asArr().back(), "role") == role) {
        // No intervening observation: coalesce adjacent same-role content.
        mistral_append_user_content(normalized.arr->back(), msg);
        continue;
      }
      // Across tool calls/results, keep chronology. This is a clearly
      // marked transport-only separator, not a new task or model result.
      Val bridge = Val::object();
      bridge["role"] = expected;
      bridge["content"] = expected == "assistant"
          ? "(Technischer Nachrichtenübergang des Raums; keine zusätzliche Modellantwort.)"
          : "(Technischer Nachrichtenübergang des Raums; kein neuer Auftrag.)";
      normalized.push(bridge);
    }
    normalized.push(msg);
    expected = role == "user" ? "assistant" : "user";
  }
  body["messages"] = normalized;
}

// The model-specific shape of a request. The chat and the prompt count
// (prompt_size) render the same template input.
inline void prepare(const Backend &be, Val &body) {
  const Val model = model_status(be);
  if (is_mistral_small4(model)) {
    prepare_mistral_request(body);
  } else if (lower(jstr(model, "file")) == "daisyrose-27b-q6_k") {
    body["chat_template_kwargs"]["reasoning_effort"] = "medium";
  }
}

// Streams one chat completion. `body` is the complete request (messages,
// tools, sampling); stream, cache and slot fields are set here.
inline ChatResult chat(const Backend &be, Val body, const Cancel *cancel, const ChatCallbacks &cb,
                       int budget_s = 3600) {
  ChatResult out;
  prepare(be, body);
  body["model"] = be.bot;
  body["stream"] = true;
  Val so = Val::object();
  so["include_usage"] = true;
  body["stream_options"] = so;
  body["cache_prompt"] = true;
  body["id_slot"] = 0;
  body["return_progress"] = true;
  if (cb.on_tokens) body["timings_per_token"] = true;

  const int64_t started = mono_ms();
  std::string buffer, http_body;
  std::map<int, ToolCall> calls;
  bool done = false;
  Clean clean, clean_thoughts;
  std::string raw_in;
  size_t checked_content = 0, checked_reasoning = 0;
  // The room ends a generation that lost its way instead of waiting for its
  // tokens to run out: the server stops when the connection closes.
  auto halt = [&](const char *why) { if (out.guard.empty()) out.guard = why; };
  auto take = [&](const std::string &text, const std::string &thought) {
    if (!thought.empty()) {
      out.reasoning += thought;
      if (cb.on_reasoning) cb.on_reasoning(thought);
      if (out.reasoning.size() >= checked_reasoning + 48) {
        checked_reasoning = out.reasoning.size();
        const size_t keep = circles(out.reasoning, false);
        if (keep != std::string::npos) {
          out.reasoning.resize(keep);
          halt("thinking");
        }
      }
    }
    if (!text.empty()) {
      out.content += text;
      if (cb.on_content) cb.on_content(text);
      if (out.content.size() >= checked_content + 48) {
        checked_content = out.content.size();
        const size_t keep = circles(out.content, in_code(out.content));
        if (keep != std::string::npos) {
          out.content.resize(keep);
          halt("repeat");
        }
      }
    }
  };
  auto handle = [&](const std::string &data) {
    if (data == "[DONE]") { done = true; return; }
    Val ev;
    if (!mj::parse(data, ev) || !ev.isObj()) return;
    if (const Val *e = ev.find("error")) {
      out.error = e->type == Val::STR ? e->str : jstr(*e, "message", "Modellfehler");
      return;
    }
    if (const Val *pp = ev.find("prompt_progress"); pp && pp->isObj() && cb.on_progress)
      cb.on_progress((long)jnum(*pp, "processed"), (long)jnum(*pp, "total"), (long)jnum(*pp, "cache"));
    if (const Val *u = ev.find("usage"); u && u->isObj()) {
      out.prompt_tokens = (long)jnum(*u, "prompt_tokens");
      out.completion_tokens = (long)jnum(*u, "completion_tokens");
      if (const Val *d = u->find("prompt_tokens_details"); d && d->isObj())
        out.cached_tokens = (long)jnum(*d, "cached_tokens");
    }
    if (const Val *t = ev.find("timings"); t && t->isObj()) {
      out.prompt_ms = jnum(*t, "prompt_ms");
      out.gen_ms = jnum(*t, "predicted_ms");
      out.tps = jnum(*t, "predicted_per_second");
      if (!out.prompt_tokens) out.prompt_tokens = (long)(jnum(*t, "prompt_n") + jnum(*t, "cache_n"));
      if (!out.cached_tokens) out.cached_tokens = (long)jnum(*t, "cache_n");
      out.completion_tokens = std::max(out.completion_tokens, (long)jnum(*t, "predicted_n"));
      if (out.completion_tokens && cb.on_tokens) cb.on_tokens(out.completion_tokens);
    }
    const Val *choices = ev.find("choices");
    if (!choices || !choices->isArr() || choices->asArr().empty()) return;
    const Val &choice = choices->asArr()[0];
    if (const Val *f = choice.find("finish_reason"); f && f->type == Val::STR) out.finish = f->str;
    const Val *delta = choice.find("delta");
    if (!delta || !delta->isObj()) return;
    auto first = [&] { if (!out.first_token_ms) out.first_token_ms = mono_ms() - started; };
    for (const char *key : {"reasoning_content", "reasoning"}) {
      const std::string r = jstr(*delta, key);
      if (r.empty()) continue;
      first();
      raw_in += r;
      std::string text, thought; // thoughts stay thoughts, whatever markup they carry
      clean_thoughts.feed(r, text, thought);
      take("", text + thought);
      break;
    }
    const std::string c = jstr(*delta, "content");
    if (!c.empty()) {
      first();
      raw_in += c;
      std::string text, thought;
      clean.feed(c, text, thought);
      take(text, thought);
    }
    if (const Val *tcs = delta->find("tool_calls"); tcs && tcs->isArr()) {
      if (!tcs->asArr().empty()) first();
      for (auto &tc : tcs->asArr()) {
        const int index = (int)jnum(tc, "index");
        const bool fresh = !calls.count(index);
        ToolCall &call = calls[index];
        const std::string previous_name = call.name;
        const std::string id = jstr(tc, "id");
        if (!id.empty()) call.id = id;
        if (const Val *fn = tc.find("function"); fn && fn->isObj()) {
          const std::string name = jstr(*fn, "name");
          if (!name.empty()) call.name = name;
          const std::string more = jstr(*fn, "arguments");
          const size_t had = call.arguments.size();
          call.arguments += more;
          // Raw markup inside the arguments: the model closed a string its
          // own way, the server's grammar still holds it inside that string,
          // and it would now write on (its answer, again and again) until
          // its tokens run out. What it meant stands before the first tag.
          if (!more.empty() && (find_tag(call.arguments, had > 24 ? had - 24 : 0) != std::string::npos || circles(call.arguments, true) != std::string::npos))
            halt("call");
        }
        if (cb.on_tool_start && (fresh || previous_name != call.name))
          cb.on_tool_start(index, call.name);
      }
    }
  };

  http::ClientOptions opt;
  opt.method = "POST";
  opt.body = mj::dump(body);
  opt.headers = be.headers();
  opt.headers.push_back({"Content-Type", "application/json"});
  opt.headers.push_back({"Accept", "text/event-stream"});
  // budget_s <= 0 is intentional for slow local CPU inference. Long
  // prefill/reasoning can be silent for minutes while still making progress.
  // Keep connection errors and explicit Stop cancellation, but do not turn
  // elapsed wall time or a quiet stream into a false model failure.
  opt.timeout_s = budget_s <= 0 ? 0 : budget_s;
  opt.connect_timeout_s = 5;
  opt.stall_s = budget_s <= 0 ? 0 : 300;
  opt.cancel = cancel;
  opt.on_data = [&](const char *data, size_t n) {
    // Stop already happened: a late body (the model was still thinking) is not
    // an answer. Curl notices the flag only about once a second, so the whole
    // reply can arrive in this callback first; it must not be shown.
    if (cancel && cancel->stopped()) return false;
    if (http_body.size() < 65536) http_body.append(data, std::min(n, 65536 - http_body.size()));
    buffer.append(data, n);
    size_t nl;
    while ((nl = buffer.find('\n')) != std::string::npos) {
      if (cancel && cancel->stopped()) return false;
      std::string line = buffer.substr(0, nl);
      buffer.erase(0, nl + 1);
      if (!line.empty() && line.back() == '\r') line.pop_back();
      if (starts_with(line, "data:")) handle(trim(line.substr(5)));
    }
    return !done && out.error.empty() && out.guard.empty();
  };
  const http::ClientResult res = http::fetch(be.url("/v1/chat/completions"), opt);
  out.cancelled = res.cancelled;
  // A stopped turn keeps what was already on screen. Text still held back
  // (a tag, a step line) is not flushed into the chat after the stop.
  if (out.guard.empty() && !out.cancelled) {
    std::string text, thought, more;
    clean_thoughts.flush(more, more);
    clean.flush(text, thought);
    take(text, more + thought);
  }
  if (!out.cancelled && out.error.empty() && out.guard.empty()) {
    if (!res.error.empty()) out.error = "Modell nicht erreichbar: " + res.error;
    else if (res.status != 200) {
      http::ClientResult shaped = res;
      shaped.body = http_body;
      out.error = error_text(shaped);
    } else if (!done && out.finish.empty()) out.error = "Antwort unvollständig (Verbindung beendet)";
  }
  out.raw = raw_in;
  for (auto &kv : calls) {
    if (kv.second.name.empty()) continue;
    if (kv.second.id.empty()) kv.second.id = "call_" + random_hex(6);
    // When the model hit its output cap immediately after starting a tool
    // call, even the empty argument stream used to be mended into valid "{}".
    // That was a truncated call, not a valid zero-argument instruction.
    if (out.finish == "length" && trim(kv.second.arguments).empty())
      kv.second.valid = false;
    mend(kv.second);
    out.calls.push_back(kv.second);
  }
  return out;
}

// ---- prompt size -------------------------------------------------------------
// The room estimated a prompt from its JSON bytes. A long tool loop on Ultron
// got past that estimate and the server refused it ("request (16497 tokens)
// exceeds the available context size"). Before every call the whole prompt
// (system, tool schemas, history, tool results, request-local cues) is now
// rendered by the server's own chat template and tokenized there. Images are
// not rendered: their tokens come from the picture's size.
static constexpr long kOutputTokens = 8192;   // the longest answer a call may write
static constexpr long kReserveTokens = 8192;  // template, counting and image slack
static constexpr long kCompactTokens = 40960; // where the history is cut to
static constexpr long kToolResultTokens = 4096; // one tool result after a cut
static constexpr double kFallbackBytesPerToken = 3.0, kFallbackMargin = 1.15;

struct PromptSize {
  long tokens = 0, images = 0, image_tokens = 0;
  bool exact = false;           // counted by the server, not estimated
  double bytes_per_token = kFallbackBytesPerToken / kFallbackMargin;
  std::string error;            // why the server could not count
};

// What a prompt may hold: the room's own limit, and never more than the
// server's context minus the answer and a reserve. A small server still keeps
// half its context for the prompt.
inline long context_budget(long room_ctx, long ctx) {
  if (ctx <= 0) return room_ctx;
  const long hard = std::max(ctx / 2, ctx - kOutputTokens - kReserveTokens);
  return room_ctx > 0 ? std::min(room_ctx, hard) : hard;
}
// A room target governs retention. An active turn may use the safe
// slot capacity. For byte estimates allow expansion only up to half
// that capacity to absorb tokenizer variance. Never infer a slot size.
inline long active_prompt_limit(long budget, long ctx, bool counted) {
  if (ctx <= 0) return budget;
  const long safe = context_budget(0, ctx);
  return counted ? safe : std::min(safe, std::max(budget, safe / 2));
}
// Where an overfull history is cut to: 40960 tokens at Ultron's 49152, the
// same share of a smaller budget.
inline long compact_target(long budget) {
  return std::max(1024L, std::min(kCompactTokens, budget * 5 / 6));
}
// The answer may write at most kOutputTokens, and no more than the context leaves.
inline long answer_tokens(long wanted, long ctx, long prompt) {
  long n = std::min(wanted > 0 ? wanted : kOutputTokens, kOutputTokens);
  if (ctx > 0 && prompt > 0) n = std::min(n, std::max(1L, ctx - prompt));
  return n;
}
// "request (16497 tokens) exceeds the available context size (16384 tokens)":
// the context the server really has (one slot of it), 0 when not named.
inline long server_ctx_from_error(const std::string &error) {
  const std::string key = "context size (";
  const size_t at = error.find(key);
  if (at == std::string::npos) return 0;
  long n = 0;
  size_t i = at + key.size();
  while (i < error.size() && std::isdigit((unsigned char)error[i])) n = n * 10 + (error[i++] - '0');
  return error.compare(i, 7, " tokens") == 0 ? n : 0;
}

// Pixel size of a JPEG or PNG; false when it is neither.
inline bool image_size(const std::string &b, long &w, long &h) {
  auto u = [&](size_t i) { return i < b.size() ? (long)(unsigned char)b[i] : 0L; };
  if (b.size() >= 24 && b.compare(0, 8, "\x89PNG\r\n\x1a\n") == 0) {
    w = (u(16) << 24) | (u(17) << 16) | (u(18) << 8) | u(19);
    h = (u(20) << 24) | (u(21) << 16) | (u(22) << 8) | u(23);
    return w > 0 && h > 0;
  }
  if (b.size() < 4 || u(0) != 0xFF || u(1) != 0xD8) return false;
  size_t i = 2;
  while (i + 3 < b.size()) {
    if (u(i) != 0xFF) return false;
    const long m = u(i + 1);
    if (m == 0xFF) { ++i; continue; }
    if (m == 0x01 || (m >= 0xD0 && m <= 0xD9)) { i += 2; continue; }
    const size_t len = (size_t)((u(i + 2) << 8) | u(i + 3));
    if (m >= 0xC0 && m <= 0xCF && m != 0xC4 && m != 0xC8 && m != 0xCC) {
      h = (u(i + 5) << 8) | u(i + 6);
      w = (u(i + 7) << 8) | u(i + 8);
      return w > 0 && h > 0;
    }
    if (len < 2) return false;
    i += 2 + len;
  }
  return false;
}
// Tokens of one image. The vision encoders in use (Qwen-VL: 14 px patches,
// merged 2x2; Gemma: a fixed 256-280 tokens per image) take one token per
// 28x28 pixels and at least 280. An image of unknown size counts as
// MAG_ROOM_IMAGE_TOKENS (1024), every image at most MAG_ROOM_IMAGE_TOKENS_MAX.
inline long image_tokens_of(const std::string &url) {
  const long cap = std::max(280L, envl("MAG_ROOM_IMAGE_TOKENS_MAX", 4096));
  long tokens = std::min(cap, std::max(280L, envl("MAG_ROOM_IMAGE_TOKENS", 1024)));
  const size_t at = url.find(";base64,");
  if (starts_with(url, "data:") && at != std::string::npos) {
    long w = 0, h = 0;
    if (image_size(b64_decode(url.substr(at + 8)), w, h))
      tokens = std::min(cap, std::max(280L, ((w + 27) / 28) * ((h + 27) / 28)));
  }
  return tokens;
}
// The messages without their images (a template must not render base64,
// and a server without a projector refuses them), and what the images take.
inline Val strip_images(const Val &messages, long &images, long &tokens) {
  Val out = Val::array();
  if (!messages.isArr()) return out;
  for (const auto &m : messages.asArr()) {
    const Val *content = m.find("content");
    if (!content || !content->isArr()) { out.push(m); continue; }
    Val copy = m, parts = Val::array();
    for (const auto &part : content->asArr()) {
      const std::string type = jstr(part, "type");
      if (type == "image_url" || type == "input_image" || type == "image") {
        ++images;
        const Val *img = part.find("image_url");
        tokens += image_tokens_of(img && img->isObj() ? jstr(*img, "url") : img ? jstr(part, "image_url") : "");
        continue;
      }
      parts.push(part);
    }
    copy["content"] = parts;
    out.push(copy);
  }
  return out;
}
// The template input of a request: messages without images, tool schemas,
// tool choice and the template switches.
inline Val template_request(const Val &body, PromptSize &size) {
  Val req = Val::object();
  const Val *messages = body.find("messages");
  req["messages"] = strip_images(messages ? *messages : Val::array(), size.images, size.image_tokens);
  for (const char *key : {"tools", "tool_choice", "parallel_tool_calls", "chat_template_kwargs"})
    if (const Val *v = body.find(key)) req[key] = *v;
  return req;
}
// The old estimate (JSON bytes) with a safety margin: what the room counts
// when the server cannot.
inline long estimate_prompt_tokens(const Val &body) {
  PromptSize size;
  const Val req = template_request(body, size);
  const double bytes = (double)mj::dump(req).size();
  return (long)(bytes / kFallbackBytesPerToken * kFallbackMargin) + 1 + size.image_tokens;
}
// One long text cut to max_bytes: its head and its end stay, the middle is
// named. False when it already fits.
inline bool clip_middle(std::string &text, size_t max_bytes) {
  if (text.size() <= max_bytes || max_bytes < 128) return false;
  // Include the marker and up to 20 decimal digits in the cap. A second
  // pass at the same cap must be a no-op, even one byte over the limit.
  constexpr size_t marker = sizeof("\n\n[…  Zeichen dieses Werkzeugergebnisses ausgelassen (Kontextgrenze) …]\n\n") - 1 + 20;
  static_assert(marker < 128);
  const size_t payload = max_bytes - marker;
  const size_t head_n = payload * 2 / 3;
  std::string head = mj::utf8_cut(text, head_n);
  size_t from = text.size() - (payload - head_n);
  while (from < text.size() && ((unsigned char)text[from] & 0xC0) == 0x80) ++from;
  const size_t omitted = from - head.size();
  text = head + "\n\n[… " + std::to_string(omitted) +
         " Zeichen dieses Werkzeugergebnisses ausgelassen (Kontextgrenze) …]\n\n" + text.substr(from);
  return true;
}
// A tool result cut to max_bytes; text parts of a result with pictures each.
inline bool clip_tool_result(Val &message, size_t max_bytes) {
  Val *content = message.find("content");
  if (!content) return false;
  if (content->type == Val::STR) return clip_middle(content->str, max_bytes);
  bool changed = false;
  if (content->isArr())
    for (auto &part : *content->arr)
      if (Val *text = part.find("text"); text && text->type == Val::STR) changed = clip_middle(text->str, max_bytes) || changed;
  return changed;
}

inline http::ClientResult post_json(const Backend &be, const std::string &path, const Val &body, int timeout_s) {
  http::ClientOptions opt;
  opt.method = "POST";
  opt.headers = be.headers();
  opt.headers.push_back({"Content-Type", "application/json"});
  opt.body = mj::dump(body);
  opt.timeout_s = timeout_s;
  opt.connect_timeout_s = 2;
  return http::fetch(be.url(path), opt);
}
// The whole prompt of `body` in tokens, counted by the server: POST
// /apply-template renders the chat template, POST /tokenize counts it. When
// the server cannot (an older server, a different one, no answer), the
// estimate with its margin stands and `error` says why.
inline PromptSize prompt_size(const Backend &be, Val body, int timeout_s = 30) {
  PromptSize size;
  prepare(be, body);
  const Val req = template_request(body, size);
  const size_t bytes = mj::dump(req).size();
  auto fallback = [&](const std::string &why) {
    size.exact = false;
    size.error = why;
    size.tokens = (long)((double)bytes / kFallbackBytesPerToken * kFallbackMargin) + 1 + size.image_tokens;
    size.bytes_per_token = kFallbackBytesPerToken / kFallbackMargin;
    return size;
  };
  const auto rendered = post_json(be, "/apply-template", req, timeout_s);
  if (!rendered.ok()) return fallback("apply-template: " + error_text(rendered));
  const Val prompt = jparse(rendered.body);
  const Val *text = prompt.find("prompt");
  if (!text || text->type != Val::STR) return fallback("apply-template: kein prompt");
  Val tok = Val::object();
  tok["content"] = text->str;
  tok["add_special"] = true;
  tok["parse_special"] = true;
  const auto counted = post_json(be, "/tokenize", tok, timeout_s);
  if (!counted.ok()) return fallback("tokenize: " + error_text(counted));
  const Val tokens = jparse(counted.body);
  const Val *list = tokens.find("tokens");
  if (!list || !list->isArr()) return fallback("tokenize: keine tokens");
  const long n = (long)list->asArr().size();
  size.exact = true;
  size.tokens = n + size.image_tokens;
  size.bytes_per_token = std::clamp((double)bytes / (double)std::max(1L, n), 1.0, 8.0);
  return size;
}

// ---- slot actions (all need --slot-save-path on the server) ---------------
inline bool slot_action(const Backend &be, const std::string &action, const std::string &filename,
                        std::string *error = nullptr, int timeout_s = 120) {
  http::ClientOptions opt;
  opt.method = "POST";
  opt.headers = be.headers();
  opt.headers.push_back({"Content-Type", "application/json"});
  Val body = Val::object();
  if (!filename.empty()) body["filename"] = filename;
  opt.body = mj::dump(body);
  opt.timeout_s = timeout_s;
  const auto res = http::fetch(be.url("/slots/0?action=" + action), opt);
  if (res.ok()) return true;
  if (error) *error = error_text(res);
  return false;
}
// Empties the slot's KV cache. A running task defers the erase on the server,
// so the caller cancels its own request first.
inline bool slot_erase(const Backend &be, std::string *error = nullptr) {
  return slot_action(be, "erase", "", error, 60);
}
inline bool slot_save(const Backend &be, const std::string &file, std::string *error = nullptr) {
  return slot_action(be, "save", file, error);
}
inline bool slot_restore(const Backend &be, const std::string &file, std::string *error = nullptr) {
  return slot_action(be, "restore", file, error);
}

inline bool healthy(const Backend &be) {
  http::ClientOptions opt;
  opt.headers = be.headers();
  opt.timeout_s = 4;
  opt.connect_timeout_s = 2;
  return http::fetch(be.url("/health"), opt).status == 200;
}

inline Val props(const Backend &be) {
  http::ClientOptions opt;
  opt.headers = be.headers();
  opt.timeout_s = 6;
  opt.connect_timeout_s = 2;
  const auto res = http::fetch(be.url("/props"), opt);
  return res.ok() ? jparse(res.body) : Val();
}

} // namespace mag::llm
