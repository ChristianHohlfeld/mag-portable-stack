// Room state: configuration, the event bus and the single message store.
// Everything in the timeline is a message (text, bot work, files, 3D results);
// each one is a JSON file under STATE/messages, attachments under STATE/files.
// Every bot has a conversation of its own: `bot` of a message names whose it is.
#pragma once
#include "reply_filter.hpp"
#include "util.hpp"

#include <condition_variable>
#include <deque>
#include <regex>
#include <set>

namespace mag {

struct Config {
  std::string state_dir, files_dir, web_dir, bind_host, bridge_ip, gateway, models_status,
      models_control, idol_url, rtc_url, stt_url, guest_run, agent_ctl, brave_key, browser_binary,
      version, access_file, s23_token_file;
  bool sudo = true; // the guest wrappers run through sudo (off only for the test fixture)
  // An answer writes at most 8192 tokens: the room keeps that much of the
  // context free for it (llm::kOutputTokens).
  int port = 8766, bridge_port = 8767, max_steps = 48, turn_budget_s = 3600, tool_timeout_s = 900,
      max_tokens = 8192, s23_port = 18721;
  static Config from_env() {
    Config c;
    c.state_dir = env("MAG_ROOM_STATE", "/var/lib/magbot/room");
    c.files_dir = c.state_dir + "/files";
    c.web_dir = env("MAG_ROOM_WEB", "/opt/mag-stack/current/web");
    c.bind_host = env("MAG_ROOM_BIND", "127.0.0.1");
    c.port = (int)envl("MAG_ROOM_PORT", 8766);
    c.bridge_ip = "192.168.122.1";
    c.bridge_port = (int)envl("MAG_ROOM_BRIDGE_PORT", 8767);
    // Empty gateway: talk to the llama-server ports directly (tests, dev).
    c.gateway = env("MAG_ROOM_GATEWAY", "http://127.0.0.1:8080");
    if (c.gateway == "direct") c.gateway.clear();
    c.models_status = env("MAG_MODELS_STATUS", "/run/mag-models/status.json");
    c.models_control = env("MAG_MODELS_CONTROL", "/var/lib/mag-models/control");
    c.idol_url = env("MAG_IDOL_URL", "http://127.0.0.1:8793");
    c.rtc_url = "http://127.0.0.1:18784";
    c.guest_run = env("MAG_ROOM_GUEST_RUN", "/usr/local/sbin/magbot-guest-run");
    c.agent_ctl = env("MAG_ROOM_AGENT_CTL", "/usr/local/sbin/magbot-agent-ctl");
    c.sudo = env("MAG_ROOM_NO_SUDO") != "1";
    c.brave_key = env("BRAVE_API_KEY", env("MAG_ROOM_BRAVE_KEY"));
    c.stt_url = env("MAG_STT_URL", "http://127.0.0.1:8194");
    // The control daemon of Chris's phone (devices/s23), if he runs it. Its token is read when it is needed.
    c.s23_port = (int)envl("MAG_S23_PORT", 18721);
    c.s23_token_file = env("MAG_S23_TOKEN_FILE", "/run/mag-s23/token");
    c.browser_binary = env("MAG_BROWSER_BINARY", "/opt/mag-stack/current/bin/mag-browser");
    c.access_file = c.state_dir + "/access.json";
    return c;
  }
};

// ------------------------------------------------------------------ events
// One ordered stream. A subscriber that falls too far behind is closed; the
// client then reconnects and resyncs from a snapshot, so nothing is lost.
struct Subscriber {
  std::mutex mu;
  std::condition_variable cv;
  std::deque<std::string> queue;
  bool overflow = false;
};

class Bus {
public:
  uint64_t publish(const char *type, Val payload) {
    std::lock_guard<std::mutex> lk(mu_);
    if (!payload.isObj()) payload = Val::object();
    payload["t"] = type;
    payload["seq"] = (double)++seq_;
    const std::string frame = "id: " + std::to_string(seq_) + "\ndata: " + mj::dump(payload) + "\n\n";
    for (auto &s : subs_) {
      std::lock_guard<std::mutex> sl(s->mu);
      if (s->queue.size() > 8000) s->overflow = true;
      else s->queue.push_back(frame);
      s->cv.notify_one();
    }
    return seq_;
  }
  uint64_t seq() {
    std::lock_guard<std::mutex> lk(mu_);
    return seq_;
  }
  std::shared_ptr<Subscriber> subscribe() {
    auto s = std::make_shared<Subscriber>();
    std::lock_guard<std::mutex> lk(mu_);
    subs_.insert(s);
    return s;
  }
  void unsubscribe(const std::shared_ptr<Subscriber> &s) {
    std::lock_guard<std::mutex> lk(mu_);
    subs_.erase(s);
  }

private:
  std::mutex mu_;
  uint64_t seq_ = 0;
  std::set<std::shared_ptr<Subscriber>> subs_;
};

// ------------------------------------------------------------------- store
inline std::string attachment_kind(const std::string &mime, const std::string &name) {
  if (starts_with(mime, "image/")) return "image";
  if (starts_with(mime, "audio/")) return "audio";
  if (starts_with(mime, "video/")) return "video";
  const std::string n = lower(name);
  if (ends_with(n, ".glb") || ends_with(n, ".stl") || ends_with(n, ".ply")) return "model";
  return "file";
}


// What is wrong with a list of bots, "" when nothing is. The list decides which
// VM belongs to whom, so one that is not whole is never worked with.
inline std::string registry_problem(const Val &bots) {
  if (!bots.isArr() || bots.asArr().empty()) return "keine Liste von Bots";
  std::set<std::string> ids, vms;
  std::set<int> slots;
  const auto vm_ok = [](const std::string &vm) {
    return vm.empty() || (vm.size() >= 6 && vm.size() <= 12 && vm.compare(0, 5, "agent") == 0 && vm.find_first_not_of("0123456789", 5) == std::string::npos);
  };
  for (const auto &b : bots.asArr()) {
    if (!b.isObj()) return "ein Eintrag ist kein Objekt";
    const std::string id = jstr(b, "id");
    if (id.size() < 2 || id.size() > 16 || !(id[0] >= 'a' && id[0] <= 'z') || id.find_first_not_of("abcdefghijklmnopqrstuvwxyz0123456789") != std::string::npos)
      return "ein Bot ohne gültige Kennung";
    if (!ids.insert(id).second) return "die Kennung " + id + " gibt es zweimal";
    if (!slots.insert((int)jnum(b, "slot", 0)).second) return "zwei Bots teilen einen Platz im Modell";
    const Val *reset = b.find("reset");
    std::set<std::string> own = {jstr(b, "vm"), jstr(b, "vm_pending"), reset ? jstr(*reset, "vm") : ""};
    own.erase("");
    for (const auto &vm : own) {
      if (!vm_ok(vm)) return "ungültiger VM-Name bei " + id;
      if (!vms.insert(vm).second) return "die VM " + vm + " gehört zwei Bots";
    }
  }
  return "";
}

class Room {
public:
  Config cfg;
  Bus bus;

  explicit Room(Config c) : cfg(std::move(c)) {
    for (const char *sub : {"", "/messages", "/files", "/wire", "/uploads", "/text", "/thumbs"})
      fs::create_directories(cfg.state_dir + sub);
    load();
  }

  // ---- messages -----------------------------------------------------------
  Val add(Val m) {
    std::lock_guard<std::mutex> lk(mu_);
    return add_locked(std::move(m), false);
  }

  // Acknowledge one durable message. Check retries before looking at
  // uploads, which belong to the message after first acceptance.
  int accept(Val &m, const Val &request, std::string &error) {
    std::lock_guard<std::mutex> lk(mu_);
    const std::string key = jstr(m, "client_id");
    if (!key.empty()) {
      const std::string digest = sha256_hex(mj::dump(request));
      auto prior = accepted_.find(key);
      if (prior != accepted_.end()) {
        const auto &original = messages_.at(prior->second);
        if (jstr(original, "request_hash") != digest) {
          error = "Die Sende-ID gehört bereits zu einer anderen Nachricht.";
          return 409;
        }
        m = original;
        return 200;
      }
      m["request_hash"] = digest;
    }
    Val files = Val::array();
    if (const Val *list = request.find("attachments")) {
      if (!list->isArr()) { error = "Ungültige Anhänge."; return 400; }
      std::set<std::string> seen;
      for (const auto &name : list->asArr()) {
        const auto it = staged_.find(name.asStr());
        if (it == staged_.end() || !seen.insert(it->first).second ||
            file_size(cfg.files_dir + "/" + it->first) != (int64_t)jnum(it->second.first, "size")) {
          error = "Anhang fehlt oder ist unvollständig. Bitte erneut anhängen.";
          return 409;
        }
        files.push(it->second.first);
      }
    }
    if (jstr(m, "text").empty() && files.asArr().empty()) { error = "Leere Nachricht"; return 400; }
    m["attachments"] = files;
    m = add_locked(std::move(m), true);
    if (!m.isObj()) { error = "Nachricht nicht gespeichert. Bitte erneut senden."; return 503; }
    for (const auto &file : files.asArr()) staged_.erase(jstr(file, "file"));
    if (!key.empty()) accepted_[key] = jstr(m, "id");
    return 201;
  }

  bool get(const std::string &id, Val &out) {
    std::lock_guard<std::mutex> lk(mu_);
    const auto it = messages_.find(id);
    if (it == messages_.end()) return false;
    out = it->second;
    return true;
  }

  // Applies fn and publishes the whole message. For rare, structural changes
  // (state, attachments, 3D progress); streaming uses the appenders below.
  bool update(const std::string &id, const std::function<void(Val &)> &fn, bool persist = true) {
    std::lock_guard<std::mutex> lk(mu_);
    const auto it = messages_.find(id);
    if (it == messages_.end()) return false;
    fn(it->second);
    if (persist) persist_locked(id);
    Val ev = Val::object();
    ev["m"] = it->second;
    bus.publish("message", ev);
    return true;
  }

  // Streaming text of a bot message: appended to its last text part, or to a
  // new one when the last part is a step. Order of parts is order of events.
  void append_text(const std::string &id, const std::string &delta) {
    if (delta.empty()) return;
    std::lock_guard<std::mutex> lk(mu_);
    const auto it = messages_.find(id);
    if (it == messages_.end()) return;
    Val &parts = it->second["parts"];
    if (!parts.isArr()) parts = Val::array();
    if (parts.arr->empty() || jstr(parts.arr->back(), "k") != "text") {
      Val part = Val::object();
      part["k"] = "text";
      part["text"] = "";
      parts.push(part);
    }
    Val &last = parts.arr->back();
    last["text"] = jstr(last, "text") + delta;
    Val ev = Val::object();
    ev["id"] = id;
    ev["part"] = (double)(parts.arr->size() - 1);
    ev["text"] = delta;
    bus.publish("delta", ev);
  }

  // How long the text is that a bot's answer is being written into right now
  // (its last part, when that is text).
  size_t text_len(const std::string &id) {
    std::lock_guard<std::mutex> lk(mu_);
    const auto it = messages_.find(id);
    if (it == messages_.end()) return 0;
    const Val *parts = it->second.find("parts");
    return parts && parts->isArr() && !parts->asArr().empty() && jstr(parts->asArr().back(), "k") == "text" ? jstr(parts->asArr().back(), "text").size() : 0;
  }
  // Takes back what was streamed into that text beyond `keep` bytes and puts
  // `text` there instead: a model that ran in circles keeps its first round.
  void retake_text(const std::string &id, size_t keep, const std::string &text) {
    update(id, [&](Val &m) {
      Val &parts = m["parts"];
      if (!parts.isArr()) parts = Val::array();
      if (parts.arr->empty() || jstr(parts.arr->back(), "k") != "text") {
        if (text.empty()) return;
        Val part = Val::object();
        part["k"] = "text";
        part["text"] = "";
        parts.push(part);
      }
      Val &last = parts.arr->back();
      last["text"] = mj::utf8_cut(jstr(last, "text"), keep) + text;
    }, false);
  }

  void append_reasoning(const std::string &id, const std::string &delta) {
    if (delta.empty()) return;
    std::lock_guard<std::mutex> lk(mu_);
    const auto it = messages_.find(id);
    if (it == messages_.end()) return;
    it->second["reasoning"] = jstr(it->second, "reasoning") + delta;
    Val ev = Val::object();
    ev["id"] = id;
    ev["text"] = delta;
    bus.publish("reasoning", ev);
  }

  // Adds a step part (a tool call) and returns its part index.
  int add_step(const std::string &id, const Val &step) {
    std::lock_guard<std::mutex> lk(mu_);
    const auto it = messages_.find(id);
    if (it == messages_.end()) return -1;
    Val &parts = it->second["parts"];
    if (!parts.isArr()) parts = Val::array();
    parts.push(step);
    persist_locked(id);
    Val ev = Val::object();
    ev["id"] = id;
    ev["part"] = (double)(parts.arr->size() - 1);
    ev["step"] = step;
    bus.publish("step", ev);
    return (int)parts.arr->size() - 1;
  }

  void step_output(const std::string &id, int part, const std::string &chunk) {
    if (chunk.empty()) return;
    std::lock_guard<std::mutex> lk(mu_);
    Val *step = step_locked(id, part);
    if (!step) return;
    // The stored output is a bounded tail; the full log stays in the VM.
    std::string out = jstr(*step, "output") + mj::utf8_fix(chunk);
    if (out.size() > kStepOutputMax) {
      out = tail(out, kStepOutputMax * 3 / 4);
      (*step)["cut"] = true;
    }
    (*step)["output"] = out;
    Val ev = Val::object();
    ev["id"] = id;
    ev["part"] = (double)part;
    ev["text"] = mj::utf8_fix(chunk);
    bus.publish("step_output", ev);
  }

  void update_step(const std::string &id, int part, const std::function<void(Val &)> &fn) {
    std::lock_guard<std::mutex> lk(mu_);
    Val *step = step_locked(id, part);
    if (!step) return;
    fn(*step);
    persist_locked(id);
    Val ev = Val::object();
    ev["id"] = id;
    ev["part"] = (double)part;
    ev["step"] = *step;
    bus.publish("step", ev);
  }

  // Deletes one message with its attachments. Returns the removed message so
  // the caller can clean up what lives elsewhere (Idol job directories).
  bool remove(const std::string &id, Val *removed = nullptr) {
    std::lock_guard<std::mutex> lk(mu_);
    const auto it = messages_.find(id);
    if (it == messages_.end()) return false;
    if (removed) *removed = it->second;
    drop_files_locked(it->second);
    accepted_.erase(jstr(it->second, "client_id"));
    messages_.erase(it);
    unlink((cfg.state_dir + "/messages/" + id + ".json").c_str());
    Val ev = Val::object();
    ev["id"] = id;
    bus.publish("gone", ev);
    return true;
  }

  // Empties a bot's conversation: its messages and their files. Returns what
  // was removed (for Idol cleanup).
  std::vector<Val> clear(const std::string &bot) {
    std::lock_guard<std::mutex> lk(mu_);
    std::vector<Val> gone;
    for (auto it = messages_.begin(); it != messages_.end();) {
      if (jstr(it->second, "bot") != bot) { ++it; continue; }
      gone.push_back(it->second);
      drop_files_locked(it->second);
      accepted_.erase(jstr(it->second, "client_id"));
      unlink((cfg.state_dir + "/messages/" + it->first + ".json").c_str());
      it = messages_.erase(it);
    }
    // With one bot the chat is everything there is: nothing unreadable or unsent stays either.
    if (bots_.asArr().size() < 2) {
      staged_.clear();
      std::error_code ec;
      for (const char *sub : {"/messages", "/files", "/uploads", "/text", "/thumbs"}) {
        fs::remove_all(cfg.state_dir + sub, ec);
        fs::create_directories(cfg.state_dir + sub, ec);
      }
    }
    Val ev = Val::object();
    ev["bot"] = bot;
    bus.publish("cleared", ev);
    return gone;
  }

  // Every message, or those of one bot's conversation, oldest first.
  std::vector<Val> all(const std::string &bot = "") {
    std::lock_guard<std::mutex> lk(mu_);
    std::vector<Val> out;
    for (auto &kv : messages_)
      if (bot.empty() || jstr(kv.second, "bot") == bot) out.push_back(kv.second);
    return out;
  }
  // Messages of a bot's conversation with id > after, oldest first.
  std::vector<Val> since(const std::string &after, const std::string &bot) {
    std::lock_guard<std::mutex> lk(mu_);
    std::vector<Val> out;
    for (auto it = messages_.upper_bound(after); it != messages_.end(); ++it)
      if (jstr(it->second, "bot") == bot) out.push_back(it->second);
    return out;
  }
  // Whose conversation a file is in, "" when it is in none.
  std::string bot_of_file(const std::string &stored) {
    std::lock_guard<std::mutex> lk(mu_);
    for (auto &kv : messages_)
      if (const Val *atts = kv.second.find("attachments"); atts && atts->isArr())
        for (auto &a : atts->asArr())
          if (jstr(a, "file") == stored) return jstr(kv.second, "bot");
    return "";
  }
  std::string last_id() {
    std::lock_guard<std::mutex> lk(mu_);
    return messages_.empty() ? "" : messages_.rbegin()->first;
  }
  size_t count() {
    std::lock_guard<std::mutex> lk(mu_);
    return messages_.size();
  }

  // Newest `limit` messages of a bot's conversation (before `before` when
  // given), oldest first, with the event sequence the page reflects.
  Val page(const std::string &bot, const std::string &before, size_t limit, uint64_t *seq = nullptr, bool *more = nullptr) {
    std::lock_guard<std::mutex> lk(mu_);
    if (seq) *seq = bus.seq();
    auto end = before.empty() ? messages_.end() : messages_.lower_bound(before);
    std::vector<const Val *> picked;
    auto it = end;
    if (more) *more = false;
    while (it != messages_.begin()) {
      --it;
      if (jstr(it->second, "bot") != bot) continue;
      if (picked.size() == limit) { if (more) *more = true; break; }
      picked.push_back(&it->second);
    }
    Val out = Val::array();
    for (auto r = picked.rbegin(); r != picked.rend(); ++r) out.push(**r);
    return out;
  }

  // ---- attachments --------------------------------------------------------
  // Stores bytes as a room file and returns its attachment record.
  Val store_file(const std::string &name, const std::string &data, const std::string &by) {
    const std::string safe = safe_name(name);
    const std::string stored = new_id() + "_" + safe;
    const std::string path = cfg.files_dir + "/" + stored;
    if (!write_atomic(path, data, 0640)) return Val();
    return attachment(stored, safe, (int64_t)data.size(), by);
  }
  // Adopts an existing file (moved into the store).
  Val adopt_file(const std::string &source, const std::string &name, const std::string &by) {
    const std::string safe = safe_name(name);
    const std::string stored = new_id() + "_" + safe;
    std::error_code ec;
    fs::rename(source, cfg.files_dir + "/" + stored, ec);
    if (ec) {
      fs::copy_file(source, cfg.files_dir + "/" + stored, ec);
      if (ec) return Val();
      fs::remove(source, ec);
    }
    return attachment(stored, safe, file_size(cfg.files_dir + "/" + stored), by);
  }
  std::string file_path(const std::string &stored) const {
    if (stored.empty() || stored.find('/') != std::string::npos || stored.find("..") != std::string::npos ||
        stored[0] == '.')
      return "";
    return cfg.files_dir + "/" + stored;
  }
  // A picture that was uploaded and not sent yet; not an object when there is none.
  Val staged_picture(const std::string &stored) {
    std::lock_guard<std::mutex> lk(mu_);
    const auto it = staged_.find(stored);
    return it != staged_.end() && jstr(it->second.first, "kind") == "image" ? it->second.first : Val();
  }
  // Uploads wait here until a message references them.
  void stage(const Val &att) {
    std::lock_guard<std::mutex> lk(mu_);
    staged_[jstr(att, "file")] = {att, now_s()};
    // Forget (and delete) uploads nobody sent within a day.
    for (auto it = staged_.begin(); it != staged_.end();) {
      if (now_s() - it->second.second > 86400) {
        drop_file(it->first);
        it = staged_.erase(it);
      } else ++it;
    }
  }
  // ---- bots and settings --------------------------------------------------
  Val model_config() const {
    const std::string configured = env("MAG_ROOM_MODELS_CONFIG");
    const Val conf = read_json(configured.empty() ? "/usr/local/lib/mag-models/models.json" : configured);
    if (const Val *bots = conf.find("bots"); bots && bots->isObj()) return *bots;
    return Val::object();
  }
  Val bots() {
    std::lock_guard<std::mutex> lk(mu_);
    return bots_;
  }
  Val bot(const std::string &id) {
    std::lock_guard<std::mutex> lk(mu_);
    for (auto &b : bots_.asArr())
      if (jstr(b, "id") == id) return b;
    return Val();
  }
  bool update_bot(const std::string &id, const std::function<void(Val &)> &fn) {
    std::lock_guard<std::mutex> lk(mu_);
    if (!bots_.isArr()) return false;
    for (auto &b : *bots_.arr)
      if (jstr(b, "id") == id) {
        Val before = b;
        fn(b);
        if (!save_bots_locked()) { b = std::move(before); return false; }
        return true;
      }
    return false;
  }
  // A new bot: takes a free name and a free slot of the model server (`slots`
  // of them). The record is complete once this returns ""; its VM follows.
  std::string add_bot(const std::string &name, int slots, Val &made) {
    std::lock_guard<std::mutex> lk(mu_);
    std::set<int> used;
    std::set<std::string> ids;
    for (const auto &b : bots_.asArr()) {
      used.insert((int)jnum(b, "slot", 0));
      ids.insert(jstr(b, "id"));
      if (lower(jstr(b, "name")) == lower(name)) return "Diesen Namen hat schon ein Bot.";
    }
    int slot = 0;
    while (used.count(slot)) ++slot;
    if (slot >= slots) return "Mehr als " + std::to_string(slots) + " Bots trägt das Modell nicht.";
    std::string id;
    do id = "b" + random_hex(4); while (ids.count(id));
    // The new name is this bot's address now: an earlier bearer gives it up.
    Val before = bots_;
    for (auto &b : *bots_.arr)
      if (Val *old = b.find("aliases"); old && old->isArr())
        old->arr->erase(std::remove_if(old->arr->begin(), old->arr->end(), [&](const Val &a) { return a.asStr() == lower(name); }), old->arr->end());
    made = default_bot(id, name);
    made["slot"] = (double)slot;
    bots_.push(made);
    if (!save_bots_locked()) { bots_ = std::move(before); return "Der Bot konnte nicht gespeichert werden."; }
    return "";
  }
  // The last trace of a removed bot: its record.
  bool drop_bot(const std::string &id) {
    std::lock_guard<std::mutex> lk(mu_);
    Val before = bots_, kept = Val::array();
    for (const auto &b : bots_.asArr())
      if (jstr(b, "id") != id) kept.push(b);
    if (kept.asArr().empty() || kept.asArr().size() == bots_.asArr().size()) return false;
    bots_ = std::move(kept);
    if (!save_bots_locked()) { bots_ = std::move(before); return false; }
    return true;
  }
  Val settings() {
    std::lock_guard<std::mutex> lk(mu_);
    return settings_;
  }
  bool update_settings(const std::function<void(Val &)> &fn) {
    std::lock_guard<std::mutex> lk(mu_);
    Val next = settings_;
    fn(next);
    if (!write_json(cfg.state_dir + "/settings.json", next)) return false;
    settings_ = std::move(next);
    Val ev = Val::object();
    ev["settings"] = settings_;
    bus.publish("settings", ev);
    return true;
  }

  std::mutex &mutex() { return mu_; }

private:
  static constexpr size_t kStepOutputMax = 96 * 1024;
  std::mutex mu_;
  std::map<std::string, Val> messages_;
  std::map<std::string, std::string> accepted_;
  Val add_locked(Val m, bool require_store) {
    if (jstr(m, "id").empty()) m["id"] = new_id();
    if (!m.find("ts")) m["ts"] = (double)now_ms();
    if (!m.find("state")) m["state"] = "done";
    if (jstr(m, "bot").empty()) m["bot"] = owner_locked(m);
    const std::string id = jstr(m, "id");
    if (!write_json(cfg.state_dir + "/messages/" + id + ".json", m)) {
      if (require_store) return Val();
      logf("room: message storage failed");
    }
    messages_[id] = m;
    Val ev = Val::object();
    ev["m"] = m;
    bus.publish("message", ev);
    return m;
  }


  // Whose conversation a message is that does not say so (one from before there were several).
  std::string owner_locked(const Val &m) const {
    const std::string from = jstr(m, "from");
    for (const auto &b : bots_.asArr())
      if (jstr(b, "id") == from) return from;
    return bots_.asArr().empty() ? "" : jstr(bots_.asArr()[0], "id");
  }

  std::map<std::string, std::pair<Val, int64_t>> staged_;
  Val bots_ = Val::array(), settings_ = Val::object();

  Val attachment(const std::string &stored, const std::string &name, int64_t size, const std::string &by) {
    Val a = Val::object();
    a["file"] = stored;
    a["name"] = name;
    a["mime"] = mime_for(name);
    a["size"] = (double)size;
    a["kind"] = attachment_kind(mime_for(name), name);
    a["by"] = by;
    return a;
  }

  Val *step_locked(const std::string &id, int part) {
    const auto it = messages_.find(id);
    if (it == messages_.end()) return nullptr;
    Val *parts = it->second.find("parts");
    if (!parts || !parts->isArr() || part < 0 || (size_t)part >= parts->arr->size()) return nullptr;
    Val &p = (*parts->arr)[(size_t)part];
    return jstr(p, "k") == "step" ? &p : nullptr;
  }

  void persist_locked(const std::string &id) {
    const auto it = messages_.find(id);
    if (it == messages_.end()) return;
    write_json(cfg.state_dir + "/messages/" + id + ".json", it->second);
  }

  void drop_files_locked(const Val &m) {
    if (const Val *atts = m.find("attachments"); atts && atts->isArr())
      for (auto &a : atts->asArr()) drop_file(jstr(a, "file"));
  }
  // A file of the chat with what was made from it: a document's text, its preview.
  void drop_file(const std::string &stored) const {
    const std::string path = file_path(stored);
    if (path.empty()) return;
    unlink(path.c_str());
    unlink((cfg.state_dir + "/text/" + stored + ".txt").c_str());
    unlink((cfg.state_dir + "/thumbs/" + stored + ".png").c_str());
  }

  bool save_bots_locked() {
    if (const std::string why = registry_problem(bots_); !why.empty()) {
      logf("room: bots.json not written: " + why);
      return false;
    }
    if (!write_json(cfg.state_dir + "/bots.json", bots_)) return false;
    mirror_bots_locked();
    return true;
  }
  // agents.json is made from bots.json and never read back: [{id, vm, ...}]
  // for the WebRTC gateway and the boot helper.
  void mirror_bots_locked() {
    Val agents = Val::array();
    for (auto &b : bots_.asArr()) {
      Val a = Val::object();
      a["id"] = jstr(b, "id");
      a["name"] = jstr(b, "name");
      a["vm"] = jstr(b, "vm");
      a["enabled"] = jbool(b, "enabled", true);
      const std::string pending = jstr(b, "vm_pending");
      if (!pending.empty()) a["pending_vm"] = pending;
      if (const Val *reset = b.find("reset")) a["pending_vm"] = jstr(*reset, "vm");
      agents.push(a);
    }
    if (mj::dump(read_json(cfg.state_dir + "/agents.json")) != mj::dump(agents) && !write_json(cfg.state_dir + "/agents.json", agents))
      logf("room: agents.json sync failed");
  }

  static Val default_bot(const std::string &id, const std::string &name) {
    Val b = Val::object();
    b["id"] = id;
    b["name"] = name;
    b["vm"] = "";
    b["enabled"] = true;
    b["persona"] = "";
    b["memory"] = Val::array();
    return b;
  }

  // The bots first: they say whose the messages are. A list that is damaged,
  // or missing where there was one, is never replaced: the VMs and the chats
  // of the bots in it would lose their owner. The room does not start then.
  void load_bots() {
    const std::string file = cfg.state_dir + "/bots.json";
    std::error_code ec;
    if (!fs::exists(file, ec) && !ec) {
      for (const char *sub : {"/messages", "/wire"})
        if (!fs::is_empty(cfg.state_dir + sub, ec) || ec) throw std::runtime_error("bots.json fehlt, aber es gibt Daten von Bots; aus einer Sicherung zurückholen");
      if (fs::exists(cfg.state_dir + "/agents.json", ec) || ec) throw std::runtime_error("bots.json fehlt, aber agents.json ist da; aus einer Sicherung zurückholen");
      // One model, one bot to begin with (ops/models/models.json). Its internal
      // id stays "lena": the saved messages carry it.
      bots_ = Val::array();
      bots_.push(default_bot("lena", "Nemotron"));
      if (!save_bots_locked()) throw std::runtime_error("bots.json lässt sich nicht schreiben");
      return;
    }
    bots_ = read_json(file);
    if (const std::string why = registry_problem(bots_); !why.empty()) throw std::runtime_error("bots.json ist beschädigt (" + why + "); nichts geändert");
    bool changed = false;
    for (auto &b : *bots_.arr) {
      // Of features and settings that are gone.
      const size_t kept = b.obj->size();
      b.obj->erase(std::remove_if(b.obj->begin(), b.obj->end(),
                                  [](const auto &kv) { return kv.first == "self" || kv.first == "plugins" || kv.first == "thinking"; }), b.obj->end());
      changed = changed || b.obj->size() != kept;
    }
    if (changed) save_bots_locked();
    else mirror_bots_locked();
  }

  void load() {
    load_bots();
    // Files are only cleaned up when every message could be read: what a
    // damaged one refers to is not known, so nothing is taken for unused.
    bool whole = true;
    std::error_code ec;
    fs::directory_iterator listed(cfg.state_dir + "/messages", ec), end;
    if (ec) whole = false;
    for (; !ec && listed != end; listed.increment(ec)) {
      const auto &entry = *listed;
      if (entry.path().extension() != ".json") continue;
      Val m = read_json(entry.path().string());
      const std::string id = jstr(m, "id");
      const Val *atts = m.find("attachments");
      if (!m.isObj() || id != entry.path().stem().string() || (atts && !atts->isArr())) {
        logf("room: message " + entry.path().filename().string() + " is not readable; it stays, and no file is cleaned up");
        whole = false;
        continue;
      }
      // A bot answer that was still streaming when the process ended is final
      // now. A job of the graphics card is not: it runs in its worker,
      // which neither knows nor cares that the room restarted. Its message
      // stays as it is and the room picks the job up again (Idol::resume).
      if (jstr(m, "state") == "streaming" && !m.find("model3d")) {
        m["state"] = "stopped";
        if (Val *parts = m.find("parts"); parts && parts->isArr())
          for (auto &p : *parts->arr)
            if (jstr(p, "k") == "step" && jstr(p, "state") == "running") p["state"] = "cancelled";
        write_json(entry.path().string(), m);
      }
      if (jstr(m, "bot").empty()) m["bot"] = owner_locked(m);
      messages_[id] = m;
      if (m.find("request_hash")) accepted_[jstr(m, "client_id")] = id;
    }
    if (ec) whole = false;
    if (whole) tidy_files();
    else logf("room: files are not cleaned up at this start");
    for (auto &entry : fs::directory_iterator(cfg.state_dir + "/uploads", ec)) fs::remove(entry.path(), ec);
    // Two switches, nothing else: may the bot use the internet, and may it act
    // without asking first (buying always asks).
    const Val saved = read_json(cfg.state_dir + "/settings.json");
    const Val *assist = saved.find("assist");
    settings_ = Val::object();
    settings_["web"] = jbool(saved, "web", true);
    settings_["assist"]["auto"] = assist && jbool(*assist, "auto", false);
    // What earlier versions kept there goes from the file, too.
    if (saved.isObj() && mj::dump(saved) != mj::dump(settings_)) write_json(cfg.state_dir + "/settings.json", settings_);
  }

  // Files nobody references: an upload of today that is not sent yet can still
  // be sent; anything older (a crash between store and message) goes.
  void tidy_files() {
    std::error_code ec;
    std::set<std::string> used;
    for (auto &kv : messages_)
      if (const Val *atts = kv.second.find("attachments"); atts && atts->isArr())
        for (auto &a : atts->asArr()) used.insert(jstr(a, "file"));
    for (auto &entry : fs::directory_iterator(cfg.files_dir, ec)) {
      const std::string stored = entry.path().filename().string();
      if (used.count(stored)) continue;
      struct stat st{};
      const size_t cut = stored.find('_');
      if (stat(entry.path().c_str(), &st) == 0 && now_s() - st.st_mtime < 86400 && cut != std::string::npos) {
        staged_[stored] = {attachment(stored, stored.substr(cut + 1), st.st_size, "chris"), st.st_mtime};
        used.insert(stored);
      } else fs::remove(entry.path(), ec);
    }
    for (const char *sub : {"/text", "/thumbs"}) // <file>.txt, <file>.png
      for (auto &entry : fs::directory_iterator(cfg.state_dir + sub, ec)) {
        const std::string name = entry.path().filename().string();
        if (name.size() < 5 || !used.count(name.substr(0, name.size() - 4))) fs::remove(entry.path(), ec);
      }
  }
};

} // namespace mag
