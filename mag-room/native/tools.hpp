// The bots' tools: a short, fixed list (stable order, so the prompt prefix
// stays cacheable). Each call returns the text the model reads; what the
// user sees (real command, live output, runtime) is the step in the message.
#pragma once
#include "room.hpp"
#include "site.hpp"
#include "vm.hpp"

#include <algorithm>
#include <cmath>
#include <regex>
#include <set>

namespace mag::tools {

struct Ctx {
  Room &room;
  vm::Guests &guests;
  Val bot;                 // bot record (id, name, vm, ...)
  std::string message_id;  // the bot message this call belongs to
  const Cancel *cancel = nullptr;
  bool web = true;         // room setting: internet tools allowed
  std::function<void(const std::string &)> output;       // live output of the step
  std::function<void(const Val &)> attach;               // add a file to the bot message
  std::function<void(const Val &)> page;                 // show a published page in the bot message
  // A picture from words (the Idol worker's FLUX.2 klein): (prompt, width, height, by, error) -> message id.
  std::function<std::string(const std::string &, int, int, const std::string &, std::string &, const std::string &)> imagine; // ..., then_video
  // A video with its sound (the Idol worker's HyperFlow H3 Flash): (picture's name or "", prompt, by, error, seconds, use) -> message id.
  std::function<std::string(const std::string &, const std::string &, const std::string &, std::string &, int, const std::string &)> film; // picture, prompt, by, error, seconds, use
  // A video of the chat goes on (Idol::extend): (video's name or "", prompt, by, error, seconds) -> message id.
  std::function<std::string(const std::string &, const std::string &, const std::string &, std::string &, int)> extend;
  // A 3D model from a picture of the chat (photo to 3D): (picture's name, quality, by, error) -> message id.
  std::function<std::string(const std::string &, const std::string &, const std::string &, std::string &)> model;
};

struct Result {
  std::string text; // goes back to the model
  bool ok = true;
  std::string shown = {}; // what the step shows in the chat, where the text is meant for the bot alone (empty: the text)
  bool offline = false;   // it needs the internet, and Chris switched that off: the turn ends and says so
};
// A result whose text tells the bot what to do next; Chris reads in the step what happened.
inline Result told(std::string bot, std::string chat, bool ok = true) {
  Result r{std::move(bot), ok};
  r.shown = std::move(chat);
  return r;
}

// Orders for the graphics card: they run in the background.
inline bool is_job(const std::string &name) { return name == "image_generate" || name == "video_generate" || name == "photo_to_3d"; }

// A command that does nothing but wait and look whether something came.
inline bool only_waits(const std::string &command) {
  bool sleeps = false;
  std::string part;
  const auto harmless = [&](std::string p) {
    p = trim(p);
    for (const char *lead : {"do ", "then ", "while ", "until "}) if (starts_with(p, lead)) p = trim(p.substr(std::string(lead).size()));
    if (starts_with(p, "sleep ")) return sleeps = true;
    const std::string word = p.substr(0, p.find_first_of(" \t"));
    static const std::set<std::string> looks = {"", "echo", "date", "true", "ls", "find", "stat", "test", "[", "for", "done", "do", "seq", "wait", "cd", "break", "fi", "if", "head", "tail", "grep", "wc", "sort", "file"};
    return looks.count(word) > 0;
  };
  for (const char c : command + "\n") {
    if (c != '\n' && c != ';' && c != '&' && c != '|') { part += c; continue; }
    if (!harmless(part)) return false;
    part.clear();
  }
  return sleeps;
}

inline Val fn(const char *name, const char *description, const char *params_json) {
  Val f = Val::object();
  f["name"] = name;
  f["description"] = description;
  f["parameters"] = jparse(params_json);
  Val t = Val::object();
  t["type"] = "function";
  t["function"] = f;
  return t;
}

// Chris's phone (a Samsung S23) through its control daemon on this host
// (devices/s23: loopback, a bearer token, one session). He alone starts that
// daemon. Without its token the phone tools are not offered at all, and
// s23pub on port 8720 is never spoken to from here.
inline std::string phone_token(const Config &cfg) {
  const std::string token = trim(slurp(cfg.s23_token_file));
  return token.size() >= 16 && cfg.s23_port != 8720 ? token : "";
}

// Same list, same order, for every request of a bot: it is part of the prompt
// the model server keeps, and every word of it is read before the first answer.
inline Val schemas(bool has_vm, bool phone = false) {
  Val list = Val::array();
  if (has_vm) {
    list.push(fn("shell", "Run a bash command in your Linux VM as user bot. Not for waiting: never call it only to sleep.",
                 R"({"type":"object","properties":{"command":{"type":"string"},"timeout_s":{"type":"integer","description":"default 300, at most 1800"}},"required":["command"]})"));
    list.push(fn("write_file", "Create or replace a text file in your VM. Below /home/bot/www it is published on your website at once.",
                 R"({"type":"object","properties":{"path":{"type":"string"},"content":{"type":"string"}},"required":["path","content"]})"));
    list.push(fn("read_file", "Read a text file of your VM (its first 8 KB; use shell for more).",
                 R"({"type":"object","properties":{"path":{"type":"string"}},"required":["path"]})"));
    list.push(fn("delete_file", "Delete a file or folder below /home/bot when Chris wants it gone.",
                 R"({"type":"object","properties":{"path":{"type":"string"}},"required":["path"]})"));
    list.push(fn("share_file", "Post a file of your VM in the chat.",
                 R"({"type":"object","properties":{"path":{"type":"string"},"name":{"type":"string"}},"required":["path"]})"));
    list.push(fn("browser_open", "Open a URL in your Chrome (logins stay). Like every browser tool it returns the page with numbered elements.",
                 R"({"type":"object","properties":{"url":{"type":"string"}},"required":["url"]})"));
    list.push(fn("browser_look", "Show the current page and its numbered elements again.", R"({"type":"object","properties":{}})"));
    list.push(fn("browser_read", "Read the whole text of the current page.", R"({"type":"object","properties":{}})"));
    list.push(fn("browser_click", "Click an element by its number n, by its visible text, or at a point x/y.",
                 R"({"type":"object","properties":{"n":{"type":"integer"},"text":{"type":"string"},"x":{"type":"number"},"y":{"type":"number"}}})"));
    list.push(fn("browser_type", "Type into field n (its old text is replaced). enter: true submits.",
                 R"({"type":"object","properties":{"text":{"type":"string"},"n":{"type":"integer"},"enter":{"type":"boolean"}},"required":["text"]})"));
    list.push(fn("browser_key", "Press Enter, Tab, Escape, ArrowDown, ArrowUp, PageDown, PageUp or Backspace.",
                 R"({"type":"object","properties":{"key":{"type":"string"}},"required":["key"]})"));
    list.push(fn("browser_scroll", "Scroll the page; positive dy scrolls down.", R"({"type":"object","properties":{"dy":{"type":"integer"}}})"));
    list.push(fn("browser_back", "Go back one page.", R"({"type":"object","properties":{}})"));
    list.push(fn("browser_wait", "Wait up to 15 s for the page to load or for a text to appear on it.",
                 R"({"type":"object","properties":{"text":{"type":"string"},"seconds":{"type":"number"}}})"));
    list.push(fn("browser_login", "The page wants a login, a code, a captcha or payment data: Chris does it himself in your browser, then you go on.",
                 R"({"type":"object","properties":{"site":{"type":"string","description":"e.g. amazon.de"},"reason":{"type":"string","description":"in German, one sentence"}},"required":["site"]})"));
  }
  list.push(fn("web_search", "Search the web; returns sources with excerpts.", R"({"type":"object","properties":{"query":{"type":"string"}},"required":["query"]})"));
  list.push(fn("remember", "Remember one lasting fact about Chris or his things.", R"({"type":"object","properties":{"fact":{"type":"string"}},"required":["fact"]})"));
  list.push(fn("consent", "Ask for approval right before you buy, send something to others, publish or delete for good.",
               R"j({"type":"object","properties":{"action":{"type":"string","enum":["send","buy","delete","publish"]},"what":{"type":"string","description":"exactly what will happen, in German"},)j"
               R"j("to":{"type":"string","description":"recipient or shop"},"amount_eur":{"type":"number"}},"required":["action","what"]})j"));
  list.push(fn("routine", "Jobs you do by yourself at a time (e.g. a morning briefing): add, list, update, remove, pause, resume, run.",
               R"j({"type":"object","properties":{"action":{"type":"string","enum":["add","list","update","remove","pause","resume","run"]},"id":{"type":"string","description":"id or name of the job"},)j"
               R"j("name":{"type":"string"},"instruction":{"type":"string","description":"what to do each time, in German"},)j"
               R"j("when":{"type":"object","description":"{\"daily\":\"07:30\"} or {\"weekdays\":\"08:00\"} or {\"days\":[1,3],\"time\":\"18:00\"} (1 = Monday) or {\"every_minutes\":120} or {\"once\":\"2026-12-31 18:00\"}"}},"required":["action"]})j"));
  list.push(fn("image_generate", "Paint a picture from words. Runs in the background and posts itself.",
               R"j({"type":"object","properties":{"prompt":{"type":"string","description":"English, detailed: subject, style, light, composition"},)j"
               R"j("shape":{"type":"string","enum":["square","wide","tall"]}},"required":["prompt"]})j"));
  list.push(fn("photo_to_3d", "Make a 3D model of a picture of the chat. Takes minutes in the background and posts itself.",
               R"j({"type":"object","properties":{"image":{"type":"string","description":"file name of the picture; default the newest"},"quality":{"type":"string","enum":["fast","normal","high"]}}})j"));
  list.push(fn("video_generate",
               "Make a video with sound (480p). Takes minutes in the background and posts itself. From words alone, from a picture of the chat, or "
               "longer from any video of the chat (continue: the prompt goes on with the story, same people, place and look). The prompt is English, only spoken words stay in their language, in three paragraphs: "
               "\"integrated_multimodal_description: [Shot 1] <style>, <shot and camera>, <who is where and does what>\", "
               "\"overall_soundscape: <sounds>\", \"non_diegetic_music: <music or N/A>\". Speech: the man with a deep voice (S1) says: "
               "<d>[German] Komm her!</d>. Put in only what Chris asked for; a picture's people are \"the man in <Picture 1>\".",
               R"j({"type":"object","properties":{"prompt":{"type":"string"},"seconds":{"type":"integer","enum":[5,10]},"image":{"type":"string","description":"file name of the picture"},)j"
               R"j("as":{"type":"string","enum":["first","reference"],"description":"the picture is the first frame (default) or only shows who is in it"},)j"
               R"j("continue":{"type":"string","description":"file name of the video to make longer, or newest"}},"required":["prompt"]})j"));
  if (phone) {
    list.push(fn("s23_status", "Chris's phone (Samsung S23): whether it is connected and how large its display is.", R"({"type":"object","properties":{}})"));
    list.push(fn("s23_tap", "Tap the phone's screen, in device pixels.",
                 R"({"type":"object","properties":{"x":{"type":"integer"},"y":{"type":"integer"}},"required":["x","y"]})"));
    list.push(fn("s23_swipe", "Swipe on the phone's screen, in device pixels.",
                 R"j({"type":"object","properties":{"x1":{"type":"integer"},"y1":{"type":"integer"},"x2":{"type":"integer"},"y2":{"type":"integer"},"ms":{"type":"integer"}},"required":["x1","y1","x2","y2"]})j"));
    list.push(fn("s23_text", "Type ASCII text into the phone.", R"({"type":"object","properties":{"text":{"type":"string"}},"required":["text"]})"));
    list.push(fn("s23_key", "Send one Android key to the phone, e.g. KEYCODE_HOME.", R"({"type":"object","properties":{"key":{"type":"string"}},"required":["key"]})"));
  }
  return list;
}

// Short label of a call for the step card.
inline std::string title(const std::string &name, const Val &args) {
  auto one = [](std::string s, size_t max) {
    for (auto &c : s) if (c == '\n' || c == '\r' || c == '\t') c = ' ';
    return clip(trim(s), max, "…");
  };
  if (name == "shell") return "$ " + one(jstr(args, "command"), 140);
  if (name == "delete_file") return "Löscht " + one(jstr(args, "path"), 90);
  if (name == "write_file") return "Schreibt " + one(jstr(args, "path"), 100);
  if (name == "read_file") return "Liest " + one(jstr(args, "path"), 100);
  if (name == "browser_open") return "Öffnet " + one(jstr(args, "url"), 120);
  if (name == "browser_read") return "Liest die Seite";
  if (name == "browser_look") return "Sieht sich die Seite an";
  if (name == "browser_click")
    return args.find("n") ? "Klickt Element " + std::to_string((long)jnum(args, "n"))
         : args.find("x") ? "Klickt auf " + std::to_string((long)jnum(args, "x")) + ", " + std::to_string((long)jnum(args, "y"))
         : "Klickt " + one(jstr(args, "text", jstr(args, "selector")), 80);
  if (name == "browser_type") return "Tippt " + one(jstr(args, "text"), 60) + (args.find("n") ? " in Feld " + std::to_string((long)jnum(args, "n")) : "");
  if (name == "browser_key") return "Taste " + one(jstr(args, "key"), 30);
  if (name == "browser_login") return "Braucht dich bei " + one(jstr(args, "site"), 60);
  if (name == "browser_wait") return "Wartet" + (jstr(args, "text").empty() ? std::string() : " auf " + one(jstr(args, "text"), 60));
  if (name == "browser_scroll") return "Scrollt";
  if (name == "browser_back") return "Zurück";
  if (name == "share_file") return "Teilt " + one(jstr(args, "path"), 100);
  if (name == "web_search") return "Sucht: " + one(jstr(args, "query"), 120);
  if (name == "remember") return "Merkt sich etwas";
  if (name == "consent") return "Fragt um Freigabe: " + one(jstr(args, "what"), 80);
  if (name == "routine") {
    const std::string action = jstr(args, "action");
    return action == "add" ? "Richtet den Job " + one(jstr(args, "name"), 60) + " ein" : action == "list" ? "Sieht die Jobs durch"
         : action == "update" ? "Ändert den Job " + one(jstr(args, "id"), 40)
         : "Job " + one(jstr(args, "id"), 40) + ": " + (action == "remove" ? "löschen" : action == "pause" ? "pausieren" : action == "resume" ? "fortsetzen" : action == "run" ? "jetzt ausführen" : action);
  }
  if (name == "image_generate") return "Malt ein Bild: " + one(jstr(args, "prompt"), 80);
  if (name == "video_generate") return "Macht ein Video: " + one(jstr(args, "prompt"), 80);
  if (name == "photo_to_3d") return "Macht ein 3D-Modell aus " + one(jstr(args, "image", "dem neuesten Bild"), 60);
  if (name == "s23_status") return "S23: Zustand";
  if (name == "s23_tap") return "S23: tippt auf " + std::to_string((long)jnum(args, "x")) + ", " + std::to_string((long)jnum(args, "y"));
  if (name == "s23_swipe") return "S23: wischt";
  if (name == "s23_text") return "S23: schreibt " + one(jstr(args, "text"), 60);
  if (name == "s23_key") return "S23: Taste " + one(jstr(args, "key"), 40);
  return name;
}

// A program, a picture, an archive: nothing in it is text for a model.
inline bool binary(const std::string &out) {
  size_t odd = 0; // bytes that are no text; what is no UTF-8 is U+FFFD after the repair
  const std::string clean = mj::utf8_fix(out);
  for (size_t at = 0; (at = clean.find("\xEF\xBF\xBD", at)) != std::string::npos; at += 3) ++odd;
  for (const unsigned char c : clean) odd += !c || (c < 32 && !strchr("\t\n\r\x1b\b\f", c)); // a few NULs are text: /proc/*/cmdline
  return odd > 16 && odd * 20 > out.size();
}
inline std::string binary_note(size_t bytes) {
  return "[" + std::to_string(bytes) + " Bytes Binärdaten, kein Text; nicht gezeigt. Was es ist, sagt file.]";
}

// Head and tail of a long output, with the place where the rest can be read.
// Binary data is only named: read as text it cost over two minutes on the CPU
// (live 2026-12-26: cat of a program) and told the bot nothing.
inline std::string for_model(const std::string &out, const std::string &log_path, size_t budget = 6000) {
  if (binary(out)) return binary_note(out.size());
  const std::string clean = mj::utf8_fix(out);
  if (clean.size() <= budget) return clean;
  std::string note = "\n[… " + std::to_string(clean.size() - budget) + " Bytes ausgelassen";
  if (!log_path.empty()) note += "; vollständig in " + log_path;
  note += " …]\n";
  return mj::utf8_cut(clean, budget / 2) + note + tail(clean, budget / 2);
}

inline Result fail(const std::string &text) { return {"Fehler: " + text, false}; }
inline Result offline() {
  Result r = fail("Internet ist in den Einstellungen ausgeschaltet.");
  r.offline = true;
  return r;
}
// A command that wants out, for the note that the internet is off: its own message only says "could not connect".
inline bool goes_online(const std::string &command) {
  static const std::regex net(R"((^|[^\w./-])(curl|wget|ping|git\s+(clone|fetch|pull|push|ls-remote)|pip3?\s+(install|download)|npm|apt(-get)?|nslookup|dig|host|ssh|nmcli)([^\w-]|$)|https?://)");
  return std::regex_search(command, net);
}

inline Result browser_result(const http::ClientResult &r, size_t budget = 6000);

// The page as the bot reads it: title, address, the elements it can act on
// (at most 40, fields and buttons before links), and the start of its text.
inline std::string page_for_model(const Val &v) {
  static constexpr size_t kElements = 40;
  struct Row { long n; int rank; const Val *e; };
  std::vector<Row> rows;
  if (const Val *els = v.find("elements"); els && els->isArr())
    for (auto &e : els->asArr()) {
      const std::string kind = lower(jstr(e, "kind"));
      const int rank = kind == "search" || kind == "text" || kind == "textarea" || kind == "email" || jbool(e, "password") ? 0
                       : kind == "button" || kind == "submit" || kind == "select" || kind == "checkbox" ? 1 : 2;
      rows.push_back({(long)jnum(e, "n"), rank, &e});
    }
  const size_t all = rows.size();
  std::stable_sort(rows.begin(), rows.end(), [](const Row &a, const Row &b) { return a.rank < b.rank; });
  if (rows.size() > kElements) rows.resize(kElements);
  std::sort(rows.begin(), rows.end(), [](const Row &a, const Row &b) { return a.n < b.n; });
  std::string out = "Seite: " + clip(jstr(v, "title"), 140) + "\nURL: " + clip(jstr(v, "url"), 300) + "\n";
  if (jbool(v, "blocked")) out += "Achtung: Die Seite zeigt eine Prüfung (Captcha). Rufe browser_login auf.\n";
  const double height = jnum(v, "height"), vh = jnum(v, "vh", 900);
  if (height > vh) out += "Gescrollt " + std::to_string((long)jnum(v, "scroll")) + " von " + std::to_string((long)(height - vh)) + " px\n";
  out += "Elemente:\n";
  for (auto &row : rows) {
    const Val &e = *row.e;
    out += std::to_string(row.n) + " " + jstr(e, "kind") + " \"" + clip(jstr(e, "label"), 100) + "\"";
    if (const std::string price = jstr(e, "price"); !price.empty()) out += " " + clip(price, 40);
    if (const std::string href = jstr(e, "href"); !href.empty()) out += " " + clip(href, 100);
    if (jbool(e, "password")) out += " Passwortfeld";
    else if (row.rank == 0 && !jstr(e, "value").empty()) out += " Wert: \"" + clip(jstr(e, "value"), 110) + "\"";
    if (jbool(e, "checked")) out += " an";
    out += "\n";
  }
  if (all > rows.size()) out += "… " + std::to_string(all - rows.size()) + " weitere, nicht gezeigt\n";
  const std::string text = jstr(v, "text");
  out += "Text:\n" + clip(text, 1500, "\n… mehr mit browser_read");
  return out;
}

inline Result look(Ctx &ctx, const std::string &vm) {
  const auto r = ctx.guests.browser(vm, "GET", "/elements", "", 30, ctx.cancel);
  if (!r.error.empty() || r.status != 200) return browser_result(r, 1500);
  return {page_for_model(jparse(r.body)), true};
}

// Old guest controllers serialize CDP exceptionDetails as JSON inside the
// HTTP error string. Extract the useful message before applying any limit.
// This also works with existing guests; no VM rebuild is needed.
inline std::string browser_error_detail(const std::string &raw) {
  const std::string prefix = "Browser script: ";
  if (!starts_with(raw, prefix)) return raw;
  const Val details = jparse(raw.substr(prefix.size()));
  if (!details.isObj()) return raw;
  const Val *exception = details.find("exception");
  std::string message;
  if (exception) {
    message = jstr(*exception, "description", jstr(*exception, "value"));
    // The description may include a long stack trace. The first line is
    // the actual exception, including the stale/missing element number.
    const size_t end = message.find_first_of("\r\n");
    if (end != std::string::npos) message.resize(end);
  }
  if (trim(message).empty()) message = jstr(details, "text", "Unbekannter JavaScript-Fehler");
  return prefix + message;
}

inline Result browser_result(const http::ClientResult &r, size_t budget) {
  if (!r.error.empty()) return fail("Browser nicht erreichbar: " + r.error);
  if (r.status != 200) return fail("Browser HTTP " + std::to_string(r.status) + ": " + clip(browser_error_detail(jstr(jparse(r.body), "error", r.body)), 300));
  Val v = jparse(r.body);
  if (v.isObj()) {
    // Transport details are of no use to the model.
    Val slim = Val::object();
    for (auto &kv : *v.obj)
      if (kv.first != "udp_transport" && kv.first != "udp_port") slim[kv.first] = kv.second;
    return {clip(mj::dump(slim), budget, " …[gekürzt]"), true};
  }
  return {clip(r.body, budget, " …[gekürzt]"), true};
}

inline Result web_search(const Ctx &ctx, const std::string &query) {
  if (!ctx.web) return offline();
  const std::string key = ctx.room.cfg.brave_key;
  if (key.empty()) return fail("Websuche ist nicht eingerichtet (kein Brave-Schlüssel).");
  if (trim(query).empty() || query.size() > 600) return fail("Suchanfrage fehlt oder ist zu lang.");
  http::ClientOptions opt;
  opt.direct = false; // through the audit web proxy of the unit environment
  opt.timeout_s = 30;
  opt.cancel = ctx.cancel;
  opt.headers = {{"Accept", "application/json"}, {"X-Subscription-Token", key}};
  const auto res = http::fetch("https://api.search.brave.com/res/v1/llm/context?q=" + url_encode(query) +
                                   "&country=DE&search_lang=de&maximum_number_of_urls=4&maximum_number_of_snippets=8",
                               opt);
  if (!res.ok()) return fail("Suche nicht erreichbar (" + (res.error.empty() ? "HTTP " + std::to_string(res.status) : res.error) + ").");
  Val v = jparse(res.body);
  const Val *grounding = v.find("grounding");
  const Val *generic = grounding ? grounding->find("generic") : nullptr;
  if (!generic || !generic->isArr() || generic->asArr().empty()) return fail("Keine Treffer.");
  // Short on purpose: the model reads about 40 tokens a second, so every
  // 1,000 characters here are some ten seconds before the answer.
  std::string out;
  int n = 0;
  for (auto &hit : generic->asArr()) {
    const std::string url = jstr(hit, "url");
    if (!starts_with(url, "http")) continue;
    out += "## " + clip(jstr(hit, "title"), 120) + "\n" + clip(url, 300) + "\n";
    if (const Val *snips = hit.find("snippets"); snips && snips->isArr()) {
      size_t used = 0;
      for (auto &s : snips->asArr()) {
        if (used > 500) break;
        const std::string text = clip(s.asStr(), 600, "…");
        out += text + "\n";
        used += text.size();
      }
    }
    out += "\n";
    if (++n >= 4) break;
  }
  if (out.empty()) return fail("Keine Treffer.");
  return {clip(out, 3200, "\n…[gekürzt]"), true};
}

// One call to the phone's control daemon. Everything but the status needs
// the daemon's single session: it is taken for this call and given back.
inline Result phone(const std::string &name, const Val &args, Ctx &ctx) {
  const Config &cfg = ctx.room.cfg;
  const std::string token = phone_token(cfg);
  if (token.empty()) return fail("Die S23-Steuerung ist nicht eingerichtet. Chris startet sie selbst.");
  auto ask = [&](const std::string &method, const std::string &path, const std::string &body, const std::string &session) {
    http::ClientOptions opt;
    opt.method = method;
    opt.body = body;
    opt.timeout_s = 8;
    opt.connect_timeout_s = 2;
    opt.cancel = ctx.cancel;
    opt.headers = {{"Authorization", "Bearer " + token}, {"Content-Type", "application/json"}};
    if (!session.empty()) opt.headers.push_back({"X-S23-Session", session});
    return http::fetch("http://127.0.0.1:" + std::to_string(cfg.s23_port) + path, opt);
  };
  const char *down = "Die S23-Steuerung ist nicht erreichbar. Chris startet sie selbst.";
  if (name == "s23_status") {
    const auto res = ask("GET", "/v1/status", "", "");
    if (!res.error.empty() || !res.status) return fail(down);
    return res.status == 200 ? Result{clip(res.body, 2000), true} : fail("S23 antwortet mit HTTP " + std::to_string(res.status) + ".");
  }
  std::string method = "POST", path;
  Val body = Val::object();
  if (name == "s23_tap") {
    path = "/v1/input/tap";
    for (const char *key : {"x", "y"}) body[key] = (double)(long)jnum(args, key);
  } else if (name == "s23_swipe") {
    path = "/v1/input/swipe";
    for (const char *key : {"x1", "y1", "x2", "y2"}) body[key] = (double)(long)jnum(args, key);
    body["ms"] = (double)std::clamp((long)jnum(args, "ms", 120), 1L, 5000L);
  } else if (name == "s23_text") {
    path = "/v1/input/text";
    body["text"] = jstr(args, "text");
  } else if (name == "s23_key") {
    path = "/v1/input/key";
    body["key"] = jstr(args, "key");
  } else {
    return fail("Unbekanntes Werkzeug: " + name);
  }
  const auto open = ask("POST", "/v1/session", "{}", "");
  if (!open.error.empty() || !open.status) return fail(down);
  if (open.status == 409) return fail("Das Handy wird gerade von jemand anderem gesteuert.");
  const std::string session = jstr(jparse(open.body), "session");
  if (open.status != 200 || session.empty()) return fail("Die S23-Steuerung hat keine Sitzung gegeben (HTTP " + std::to_string(open.status) + ").");
  const auto res = ask(method, path, method == "GET" ? "" : mj::dump(body), session);
  ask("DELETE", "/v1/session", "", session);
  if (!res.error.empty() || !res.status) return fail(down);
  if (res.status != 200) return fail("S23 " + path + ": HTTP " + std::to_string(res.status) + " " + clip(res.body, 300));
  return {res.body.empty() ? "ok" : clip(res.body, 2000), true};
}

// Host-authored observation in the assigned guest, never model-authored stdout.
// Only regular files below the bot's home; return a bounded preview and hash.
inline Val observe_file(vm::Guests &guests, const std::string &vm, const std::string &path,
                        bool metadata_only, const Cancel *cancel = nullptr) {
  if (path.empty() || path.size() > 4096 || path.find('\0') != std::string::npos) return Val();
  const std::string code = R"MAGPY(import os,sys,stat,hashlib,json
home=os.path.realpath(os.path.expanduser('~'))
p=os.path.realpath(os.path.join(home,sys.argv[1]))
if p==home or not p.startswith(home+os.sep): sys.exit('outside home')
fd=os.open(p,os.O_RDONLY|os.O_NONBLOCK|os.O_NOFOLLOW)
with os.fdopen(fd,'rb') as f:
 if not stat.S_ISREG(os.fstat(f.fileno()).st_mode): sys.exit('not a regular file')
 h=hashlib.sha256(); n=0; preview=b''
 while True:
  b=f.read(65536)
  if not b: break
  h.update(b); n+=len(b)
  if sys.argv[2]=='text' and len(preview)<8192: preview+=b[:8192-len(preview)]
 print(json.dumps({'path':p,'bytes':n,'sha256':h.hexdigest(),'preview':preview.decode('utf-8','replace'),'truncated':sys.argv[2]=='text' and n>len(preview)},ensure_ascii=False))
)MAGPY";
  const auto r = guests.exec(vm, "/usr/bin/python3 -I -c " + shell_quote(code) +
                              " " + shell_quote(path) + (metadata_only ? " meta" : " text"),
                              60, cancel, {});
  if (r.code != 0 || r.cancelled || r.timed_out || r.failed_to_start || r.log_path.empty()) return Val();
  Val v = jparse(trim(r.out));
  const std::string hash = jstr(v, "sha256");
  if (!v.isObj() || jstr(v, "path").empty() || !v.find("bytes") ||
      hash.size() != 64 || hash.find_first_not_of("0123456789abcdef") != std::string::npos) return Val();
  return v;
}

inline Result call(const std::string &name, const Val &args, Ctx &ctx) {
  if (starts_with(name, "s23_")) return phone(name, args, ctx);
  const std::string vm = jstr(ctx.bot, "vm");
  const bool has_vm = vm::valid_name(vm);
  auto need_vm = [&]() -> bool { return has_vm; };

  if (name == "shell") {
    if (!need_vm()) return fail("Du hast keine eigene VM.");
    const std::string command = jstr(args, "command");
    if (trim(command).empty()) return fail("Kein Befehl angegeben.");
    int timeout = (int)jnum(args, "timeout_s", 300);
    timeout = std::max(5, std::min(timeout, std::min(1800, ctx.room.cfg.tool_timeout_s * 2)));
    Scrub clean = ctx.guests.scrub(vm);
    const auto show = [&](const std::string &text) { if (ctx.output && !text.empty()) ctx.output(text); };
    auto r = ctx.guests.exec(vm, command, timeout, ctx.cancel, [&](const std::string &chunk) { show(clean.feed(chunk)); });
    show(clean.feed("", true));
    r.out = clean.all(r.out); // before it is shortened: a cut through a key would leave half of it
    if (r.failed_to_start) return fail(r.out);
    if (r.cancelled) return {"abgebrochen (Stop)\n" + for_model(r.out, r.log_path, 2000), false};
    if (r.timed_out)
      return {"Zeitlimit von " + std::to_string(timeout) + " s überschritten; der Befehl wurde beendet.\n" +
                  for_model(r.out, r.log_path, 3000), false};
    std::string note;
    if (!ctx.web && goes_online(command))
      note = "\n(Notiz des Raums: Chris hat das Internet in den Einstellungen ausgeschaltet; kein anderer Weg führt hinaus. Sag ihm das, wenn du es dafür brauchst.)";
    return {"exit=" + std::to_string(r.code) + "\n" + for_model(r.out, r.log_path) + note, r.code == 0};
  }
  if (name == "delete_file") {
    if (!need_vm()) return fail("Du hast keine eigene VM.");
    const std::string path = trim(jstr(args, "path"));
    if (path.empty()) return fail("Pfad fehlt.");
    // Same boundary as the owner file manager: the guest resolves symlinks
    // and refuses home/outside-home paths before removing anything.
    const std::string script = "python3 -c " + shell_quote(
        "import os,sys,shutil\n"
        "home=os.path.realpath(os.path.expanduser('~'))\n"
        "p=os.path.realpath(os.path.join(home,sys.argv[1]))\n"
        "if p==home or not p.startswith(home+os.sep): sys.exit('Pfad außerhalb der VM oder Home-Verzeichnis')\n"
        "if os.path.isdir(p) and not os.path.islink(p): shutil.rmtree(p)\n"
        "else: os.remove(p)\n"
        "print(p)\n") + " " + shell_quote(path);
    const auto r = ctx.guests.exec(vm, script, 60, ctx.cancel, {});
    if (r.cancelled) return {"abgebrochen (Stop)", false};
    if (r.timed_out) return fail("Löschen hat das Zeitlimit überschritten.");
    if (r.code != 0) return fail("Löschen fehlgeschlagen: " + clip(trim(r.out), 300));
    const std::string deleted = trim(r.out);
    const std::string www = env("MAG_ROOM_GUEST_HOME", "/home/bot") + "/www";
    if (deleted == www || starts_with(deleted, www + "/")) {
      const std::string why = site::publish(ctx.guests, vm, ctx.cancel);
      if (!why.empty()) return fail("Datei gelöscht, aber Website noch nicht aktualisiert: " + why);
      return {"Gelöscht und Website aktualisiert: " + deleted, true};
    }
    return {"Gelöscht: " + deleted, true};
  }
  if (name == "read_file") {
    if (!need_vm()) return fail("Du hast keine eigene VM.");
    const Val seen = observe_file(ctx.guests, vm, jstr(args, "path"), false, ctx.cancel);
    if (!seen.isObj()) return fail("Die Datei fehlt, ist nicht lesbar oder liegt außerhalb von /home/bot.");
    return {jstr(seen, "path") + " (" + std::to_string((long)jnum(seen, "bytes")) + " Bytes" + (jbool(seen, "truncated") ? ", hier der Anfang" : "") +
                "):\n" + jstr(seen, "preview"), true};
  }
  if (name == "write_file") {
    if (!need_vm()) return fail("Du hast keine eigene VM.");
    const std::string path = jstr(args, "path");
    const Val *content = args.find("content");
    if (path.empty() || !content || content->type != Val::STR) return fail("path und content sind nötig.");
    const auto r = ctx.guests.write(vm, path, content->str, false, ctx.cancel);
    if (r.cancelled) return {"abgebrochen (Stop)", false};
    if (r.code != 0) return fail("Schreiben fehlgeschlagen: " + clip(trim(r.out), 600));
    const Val seen = observe_file(ctx.guests, vm, path, true, ctx.cancel);
    if (!seen.isObj() || jstr(seen, "sha256") != sha256_hex(content->str) ||
        jnum(seen, "bytes") != (double)content->str.size())
      return fail("Die Datei ließ sich nicht richtig schreiben.");
    std::string text = clip(trim(r.out), 400);
    // "saved <path> <n> bytes": a file of the bot's site goes online at once.
    const std::string rel = site::rel_path(jstr(seen, "path"));
    bool published = true;
    if (!rel.empty()) {
      const std::string error = site::publish(ctx.guests, vm, ctx.cancel);
      const std::string low = lower(rel);
      published = error.empty();
      if (!published) text += "\nNicht veröffentlicht: " + error;
      else if (ends_with(low, ".html") || ends_with(low, ".htm")) {
        if (ctx.page) ctx.page(site::page(jstr(ctx.bot, "id"), rel, site::title(content->str)));
        text += "\nVeröffentlicht: " + site::base_url(ctx.bot) + "/" + rel + " (Chris sieht die Seite live im Chat.)";
      } else text += "\nVeröffentlicht: " + site::base_url(ctx.bot) + "/" + rel;
    }
    return {text, published};
  }
  if (starts_with(name, "browser_")) {
    if (!need_vm()) return fail("Du hast keine eigene VM.");
    if (!ctx.web && name == "browser_open") return offline();
    // After every action the page as it is now: numbered elements for the
    // model, a picture for the step in the chat.
    const auto acted = [&](const http::ClientResult &r) -> Result {
      if (!r.error.empty() || r.status != 200) {
        // A miss is no end: the page as it is now goes along, so the next try picks a number from it.
        Result miss = browser_result(r, 1500);
        if (r.error.empty()) {
          const Result now = look(ctx, vm);
          if (now.ok) miss.text += "\nDie Seite jetzt; die alten Nummern gelten nicht mehr:\n" + now.text;
        }
        return miss;
      }
      if (env("MAG_ROOM_BROWSER_ADDR").empty()) usleep(350000); // what the click or key set off
      return look(ctx, vm);
    };
    if (name == "browser_open") {
      const std::string url = jstr(args, "url");
      if (url.empty()) return fail("url fehlt.");
      return acted(ctx.guests.browser(vm, "GET", "/navigate?url=" + url_encode(url), "", 60, ctx.cancel));
    }
    if (name == "browser_look") return look(ctx, vm);
    if (name == "browser_read") return browser_result(ctx.guests.browser(vm, "GET", "/read", "", 30, ctx.cancel), 9000);
    if (name == "browser_back") return acted(ctx.guests.browser(vm, "GET", "/back", "", 30, ctx.cancel));
    if (name == "browser_click") {
      Val body = Val::object();
      if (args.find("n")) body["n"] = jnum(args, "n");
      else if (args.find("x") && args.find("y")) { body["x"] = jnum(args, "x"); body["y"] = jnum(args, "y"); }
      else if (!jstr(args, "text").empty()) body["text"] = jstr(args, "text");
      else if (!jstr(args, "selector").empty()) body["selector"] = jstr(args, "selector");
      else return fail("n, x/y, text oder selector ist nötig.");
      return acted(ctx.guests.browser(vm, "POST", "/click", mj::dump(body), 45, ctx.cancel));
    }
    if (name == "browser_type") {
      Val body = Val::object();
      body["text"] = jstr(args, "text");
      if (args.find("n")) body["n"] = jnum(args, "n");
      else if (!jstr(args, "selector").empty()) body["selector"] = jstr(args, "selector");
      const bool enter = jbool(args, "enter");
      body["enter"] = enter;
      const auto typed = ctx.guests.browser(vm, "POST", "/type", mj::dump(body), 60, ctx.cancel);
      if (!typed.error.empty() || typed.status != 200) return acted(typed);
      // HTTP success is not proof that an editable field received text.
      const Val ack = jparse(typed.body);
      if (!jbool(ack, "typed_verified"))
        return fail("Der Browser hat die Eingabe im aktiven Feld nicht bestätigt. "
                    "Mit browser_look das Feld prüfen und über n/selector erneut versuchen.");
      Result seen = acted(typed);
      if (seen.ok)
        seen.text = "Eingabe im aktiven Feld verifiziert. " +
                    std::string(enter ? "Enter wurde ausgelöst; Seitenänderung anhand URL/Ergebnissen prüfen.\n"
                                      : "Enter wurde NICHT gedrückt; Eingabe allein startet keine Suche. "
                                        "Jetzt browser_key Enter oder den Suchbutton verwenden.\n") + seen.text;
      return seen;
    }
    if (name == "browser_key") {
      const std::string key = jstr(args, "key");
      static const std::set<std::string> keys = {"Enter", "Tab", "Escape", "ArrowDown", "ArrowUp", "ArrowLeft", "ArrowRight", "PageDown", "PageUp", "Backspace", "Home", "End", "Space"};
      if (!keys.count(key)) return fail("Taste: Enter, Tab, Escape, ArrowDown, ArrowUp, ArrowLeft, ArrowRight, PageDown, PageUp, Backspace, Home, End oder Space.");
      return acted(ctx.guests.browser(vm, "GET", "/key?key=" + url_encode(key == "Space" ? " " : key), "", 30, ctx.cancel));
    }
    if (name == "browser_wait") {
      Val body = Val::object();
      body["ms"] = std::clamp(jnum(args, "seconds", 2) * 1000, 100.0, 15000.0);
      if (!jstr(args, "text").empty()) body["text"] = jstr(args, "text");
      const auto r = ctx.guests.browser(vm, "POST", "/wait", mj::dump(body), 30, ctx.cancel);
      if (!r.error.empty() || r.status != 200) return browser_result(r, 1500);
      Result seen = look(ctx, vm);
      if (!jstr(args, "text").empty() && !jbool(jparse(r.body), "found")) seen.text = "»" + jstr(args, "text") + "« ist nach dem Warten nicht auf der Seite.\n" + seen.text;
      return seen;
    }
    if (name == "browser_scroll") {
      Val body = Val::object();
      body["dy"] = std::to_string((int)jnum(args, "dy", 600)); // text: older controllers ignore a number
      return acted(ctx.guests.browser(vm, "POST", "/scroll", mj::dump(body), 30, ctx.cancel));
    }
    return fail("Unbekanntes Browser-Werkzeug.");
  }
  if (name == "share_file") {
    if (!need_vm()) return fail("Du hast keine eigene VM.");
    const std::string path = jstr(args, "path");
    if (path.empty()) return fail("path fehlt.");
    std::string label = jstr(args, "name");
    if (label.empty()) label = path.substr(path.find_last_of('/') == std::string::npos ? 0 : path.find_last_of('/') + 1);
    // The VM uploads to the bridge with its own token; the bridge attaches the
    // file to this bot's current message.
    const std::string script = "set -e\nf=$(readlink -f -- " + shell_quote(path) + ")\ntest -f \"$f\"\n" +
                               "curl -fsS --max-time 120 -X POST --data-binary @\"$f\" " +
                               shell_quote(ctx.guests.bridge("/ingest?token=" + ctx.guests.token(vm) + "&name=" + url_encode(label)));
    const auto r = ctx.guests.exec(vm, script, 150, ctx.cancel, {});
    if (r.cancelled) return {"abgebrochen (Stop)", false};
    if (r.code != 0) return fail("Teilen fehlgeschlagen (Datei vorhanden und kleiner als 64 MB?): " + clip(trim(r.out), 300));
    return {"Datei im Chat gepostet: " + label, true};
  }
  if (name == "web_search") return web_search(ctx, jstr(args, "query"));
  if (name == "remember") {
    const std::string fact = clip(trim(jstr(args, "fact")), 500);
    if (fact.empty()) return fail("fact fehlt.");
    bool duplicate = false;
    if (!ctx.room.update_bot(jstr(ctx.bot, "id"), [&](Val &b) {
      Val &mem = b["memory"];
      if (!mem.isArr()) mem = Val::array();
      for (auto &m : mem.asArr())
        if (jstr(m, "text") == fact) duplicate = true;
      if (duplicate) return;
      Val entry = Val::object();
      entry["ts"] = (double)now_s();
      entry["text"] = fact;
      mem.push(entry);
      while (mem.arr->size() > 60) mem.arr->erase(mem.arr->begin());
    })) return fail("Erinnerung nicht gespeichert.");
    return {duplicate ? "Schon gemerkt." : "Gemerkt.", true};
  }
  if (name == "image_generate") {
    if (!ctx.imagine) return fail("Bilder malen ist hier nicht eingerichtet.");
    const std::string shape = jstr(args, "shape", "square");
    const int w = shape == "wide" ? 1344 : shape == "tall" ? 768 : 1024, h = shape == "wide" ? 768 : shape == "tall" ? 1344 : 1024;
    std::string error;
    const std::string id = ctx.imagine(jstr(args, "prompt"), w, h, jstr(ctx.bot, "id"), error, "");
    if (id.empty()) return fail(error.empty() ? "Das Bild wurde nicht in Auftrag gegeben." : error);
    return told("Bestellt: Das Ergebnis erscheint von selbst im Chat. Warte nicht darauf; sag Chris in einem Satz, dass es läuft, und beende deine Antwort.", "Das Bild wird gemalt, meist in unter einer Minute. Es erscheint als eigene Nachricht.");
  }
  if (name == "photo_to_3d") {
    if (!ctx.model) return fail("Foto zu 3D ist hier nicht eingerichtet.");
    std::string error;
    const std::string id = ctx.model(jstr(args, "image"), jstr(args, "quality", "normal"), jstr(ctx.bot, "id"), error);
    if (id.empty()) return fail(error.empty() ? "Das Modell wurde nicht in Auftrag gegeben." : error);
    return told("Bestellt: Das Ergebnis erscheint von selbst im Chat. Warte nicht darauf; sag Chris in einem Satz, dass es läuft, und beende deine Antwort.", "Das 3D-Modell entsteht in einigen Minuten und erscheint als eigene Nachricht.");
  }
  if (name == "video_generate") {
    if (!ctx.film) return fail("Videos sind hier nicht eingerichtet.");
    std::string error;
    if (const std::string from = trim(jstr(args, "continue")); !from.empty()) {
      if (!ctx.extend) return fail("Videos fortsetzen ist hier nicht eingerichtet.");
      const std::string id = ctx.extend(from == "newest" ? "" : from, jstr(args, "prompt"), jstr(ctx.bot, "id"), error,
                                        jnum(args, "seconds", 5) < 10 ? 5 : 10);
      if (id.empty()) return fail(error.empty() ? "Das Video wurde nicht fortgesetzt." : error);
      return told("Bestellt: Das Ergebnis erscheint von selbst im Chat. Warte nicht darauf; sag Chris in einem Satz, dass es läuft, und beende deine Antwort.", "Das Video wird in einigen Minuten fortgesetzt; das ganze Video erscheint als neue Nachricht.");
    }
    const std::string id = ctx.film(trim(jstr(args, "image")), jstr(args, "prompt"), jstr(ctx.bot, "id"), error,
                                    jnum(args, "seconds", 5) < 10 ? 5 : 10, jstr(args, "as") == "reference" ? "ref" : "first");
    if (id.empty()) return fail(error.empty() ? "Das Video wurde nicht in Auftrag gegeben." : error);
    return told("Bestellt: Das Ergebnis erscheint von selbst im Chat. Warte nicht darauf; sag Chris in einem Satz, dass es läuft, und beende deine Antwort.", "Das Video mit Ton entsteht in einigen Minuten und erscheint als eigene Nachricht, gekennzeichnet als KI-generiert.");
  }
  return fail("Unbekanntes Werkzeug: " + name);
}

} // namespace mag::tools
