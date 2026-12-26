// What a bot does for Chris beyond answering: asking before it acts, and jobs.
//
// Approvals (`consent`): before it buys, sends, publishes or deletes, a bot
// asks the room. One switch decides (settings `assist.auto`, "Ohne Rückfrage
// arbeiten"): on, it may; off, a card at its step waits for Chris (15
// minutes). Buying always waits for him. This covers what a bot does in its
// VM's browser or shell, which the room cannot intercept, so the rule lives
// in the tool and the prompt; plugins have their own card (mcp.hpp).
//
// Jobs (called routines in the code): an instruction for the bot at a time:
// daily, on days of the week, every n minutes, or once. One that is due
// becomes a message of the chat, which the bot answers in a normal turn.
// STATE/routines.json keeps them; a run missed while the room was down runs
// once when it is back (if it is at most 12 hours late).
#pragma once
#include "room.hpp"

#include <condition_variable>
#include <ctime>
#include <filesystem>
#include <set>

namespace mag {

class Assist {
public:
  // A field of a constant object, or null.
  static const Val &at(const Val &v, const char *key) {
    static const Val none;
    const Val *found = v.find(key);
    return found ? *found : none;
  }

  // Set by main: a job is due; post it and give its bot the turn.
  std::function<void(const Val &routine)> fire;
  // Set by main: may a job of this bot not start right now?
  std::function<bool(const std::string &bot)> busy;

  explicit Assist(Room &room) : room_(room) {
    std::thread([this] { tick(); }).detach();
  }

  // A bot asks before an action. `ask` shows the card at its step (an object)
  // and takes it away again (null). Returns what the bot reads.
  std::string consent(const std::string &bot_id, const std::string &kind, const std::string &asked, const std::string &to, double amount,
                      const Cancel *cancel, const std::function<void(const Val &)> &ask, bool &granted) {
    static const std::map<std::string, std::string> labels = {
        {"send", "Senden"}, {"buy", "Kaufen"}, {"delete", "Löschen"}, {"publish", "Veröffentlichen"}, {"routine", "Job einrichten"}};
    const auto known = labels.find(kind);
    const std::string label = known == labels.end() ? "Aktion" : known->second, what = clip(asked, 600, "…");
    granted = false;
    if (what.empty()) return "Fehler: Beschreibe in what, was genau geschehen soll.";
    if (kind == "buy" && amount <= 0) return "Fehler: Ein Kauf braucht den Betrag in amount_eur.";
    std::string decision = "allow";
    const Val settings = room_.settings();
    if (known == labels.end() || kind == "buy" || !jbool(at(settings, "assist"), "auto", false)) {
      Val card = Val::object();
      card["bot"] = bot_id;
      card["action"] = kind;
      card["label"] = label;
      card["what"] = what;
      if (!to.empty()) card["to"] = clip(to, 200, "…");
      if (amount > 0) card["amount_eur"] = amount;
      decision = await_card(card, cancel, ask);
    }
    granted = decision == "allow";
    if (granted) return "Freigegeben: " + label + ", " + what + ". Führe genau das jetzt aus, nichts darüber hinaus.";
    return std::string("Nicht freigegeben (") + (decision == "deny" ? "Chris hat abgelehnt" : decision == "stopped" ? "abgebrochen" : "keine Antwort in 15 Minuten") +
           "). Führe es nicht aus; sag Chris kurz, was offen bleibt.";
  }

  // The owner's answer to a pending card. False: no such card waits.
  // allow/deny for an action, done/cancel for a login. Only the owner's
  // request (/api/approval) gets here, never a model.
  bool decide(const std::string &id, const std::string &decision) {
    if (decision != "allow" && decision != "deny" && decision != "done" && decision != "cancel") return false;
    {
      std::lock_guard<std::mutex> lk(mu_);
      const auto it = pending_.find(id);
      if (it == pending_.end() || !it->second.empty()) return false;
      it->second = decision;
    }
    cv_.notify_all();
    return true;
  }

  // A card that waits at a bot's step until Chris decides, the turn is
  // stopped, or 15 minutes have passed. Returns the decision, "stopped" or
  // "timeout".
  std::string await_card(Val card, const Cancel *cancel, const std::function<void(const Val &)> &ask) {
    const std::string id = random_hex(8);
    card["id"] = id;
    {
      std::lock_guard<std::mutex> lk(mu_);
      pending_[id] = "";
    }
    if (ask) ask(card);
    const int64_t until = mono_ms() + 900 * 1000;
    std::string decision;
    {
      std::unique_lock<std::mutex> lk(mu_);
      for (;;) {
        if (!pending_[id].empty()) { decision = pending_[id]; break; }
        if (cancel && cancel->stopped()) { decision = "stopped"; break; }
        if (mono_ms() >= until) { decision = "timeout"; break; }
        cv_.wait_for(lk, std::chrono::milliseconds(200));
      }
      pending_.erase(id);
    }
    if (ask) ask(Val());
    return decision;
  }

  // ---- routines -------------------------------------------------------------
  Val routines() {
    std::lock_guard<std::mutex> lk(routines_mu_);
    Val all = read_json(path());
    return all.isArr() ? all : Val::array();
  }

  // `when` as the job keeps it; "" or why not in words. It is one of
  // {"daily": "07:30"} | {"weekdays": "08:00"} | {"days": [1..7], "time"} |
  // {"every_minutes": n} | {"once": "2026-11-14 18:00"}.
  static std::string parse_when(const Val *when, Val &w) {
    if (!when || !when->isObj()) return "Wann soll er laufen? when fehlt.";
    w = Val::object();
    if (const std::string t = jstr(*when, "daily"); !t.empty()) { if (!clock_ok(t)) return "Uhrzeit als HH:MM."; w["time"] = t; w["days"] = days({1, 2, 3, 4, 5, 6, 7}); }
    else if (const std::string t = jstr(*when, "weekdays"); !t.empty()) { if (!clock_ok(t)) return "Uhrzeit als HH:MM."; w["time"] = t; w["days"] = days({1, 2, 3, 4, 5}); }
    else if (const Val *d = when->find("days"); d && d->isArr()) {
      const std::string t = jstr(*when, "time");
      if (!clock_ok(t)) return "Uhrzeit als HH:MM.";
      std::vector<int> list;
      for (auto &x : d->asArr()) if (x.type == Val::NUM && x.num >= 1 && x.num <= 7) list.push_back((int)x.num);
      if (list.empty()) return "Wochentage als Zahlen 1 (Montag) bis 7 (Sonntag).";
      w["time"] = t;
      w["days"] = days(list);
    } else if (when->find("every_minutes")) {
      const double n = jnum(*when, "every_minutes");
      if (!std::isfinite(n) || n < 1 || n > 60.0 * 24 * 31 || std::floor(n) != n)
        return "Intervall muss eine ganze Zahl von 1 bis 44640 Minuten sein.";
      w["every_minutes"] = n;
    } else if (const std::string t = jstr(*when, "once"); !t.empty()) {
      const int64_t at = parse_local(t);
      if (at <= now_s()) return "Der Zeitpunkt (JJJJ-MM-TT HH:MM) muss in der Zukunft liegen.";
      w["once"] = (double)at;
    } else {
      return "when kennt daily, weekdays, days mit time, every_minutes oder once.";
    }
    return "";
  }

  std::string add(const Val &in, const std::string &bot_id, Val &out) {
    const std::string name = clip(trim(jstr(in, "name")), 80, ""), text = clip(trim(jstr(in, "instruction")), 2000, "…");
    if (name.empty() || text.empty()) return "Ein Job braucht name und instruction.";
    Val w;
    if (const std::string why = parse_when(in.find("when"), w); !why.empty()) return why;
    std::unique_lock<std::mutex> lk(routines_mu_);
    Val all = read_json(path());
    if (!all.isArr()) all = Val::array();
    if (all.asArr().size() >= 20) return "Es gibt schon 20 Jobs; erst einen löschen.";
    Val r = Val::object();
    r["id"] = random_hex(6);
    r["name"] = name;
    const Val bots = room_.bots();
    std::string who = bot_id;
    if (who.empty() && !bots.asArr().empty()) who = jstr(bots.asArr()[0], "id");
    for (auto &b : bots.asArr())
      if (const std::string want = lower(trim(jstr(in, "bot"))); !want.empty() && (want == jstr(b, "id") || want == lower(jstr(b, "name")))) who = jstr(b, "id");
    r["bot"] = who;
    r["instruction"] = text;
    r["when"] = w;
    r["by"] = bot_id;
    r["created"] = (double)now_s();
    r["paused"] = false;
    r["next"] = (double)next_after(w, now_s());
    all.push(r);
    write_json(path(), all);
    out = r;
    lk.unlock();
    publish();
    return "";
  }

  // A routine changed (by Chris in its bot's sheet, or by a bot): any of name,
  // instruction, when and bot; the next run follows the new when. "" or why not.
  std::string update(const std::string &id, const Val &in, Val &out) {
    Val w;
    if (in.find("when"))
      if (const std::string why = parse_when(in.find("when"), w); !why.empty()) return why;
    {
      std::lock_guard<std::mutex> lk(routines_mu_);
      Val all = read_json(path());
      if (!all.isArr()) return "Diesen Job gibt es nicht.";
      bool found = false;
      for (auto &r : *all.arr) {
        if (jstr(r, "id") != id && lower(jstr(r, "name")) != lower(id)) continue;
        found = true;
        if (const std::string name = clip(trim(jstr(in, "name")), 80, ""); !name.empty()) r["name"] = name;
        if (const std::string text = clip(trim(jstr(in, "instruction")), 2000, "…"); !text.empty()) r["instruction"] = text;
        if (const std::string want = lower(trim(jstr(in, "bot"))); !want.empty())
          for (auto &b : room_.bots().asArr())
            if (want == jstr(b, "id") || want == lower(jstr(b, "name"))) r["bot"] = jstr(b, "id");
        if (w.isObj()) { r["when"] = w; r["next"] = (double)next_after(w, now_s()); }
        r["changed"] = (double)now_s();
        out = r;
        break;
      }
      if (!found) return "Diesen Job gibt es nicht.";
      write_json(path(), all);
    }
    publish();
    return "";
  }

  // pause | resume | remove | run; "" or why not. `only`: a bot sees and
  // changes nothing but its own jobs.
  std::string act(const std::string &id, const std::string &what, const std::string &only = "") {
    Val due;
    {
      std::lock_guard<std::mutex> lk(routines_mu_);
      Val all = read_json(path());
      if (!all.isArr()) return "Es gibt keine Jobs.";
      Val kept = Val::array();
      bool found = false;
      for (auto &r : all.asArr()) {
        const bool named = jstr(r, "id") == id || lower(jstr(r, "name")) == lower(id);
        if (!named || (!only.empty() && jstr(r, "bot") != only)) { kept.push(r); continue; }
        found = true;
        if (what == "remove") continue;
        Val c = r;
        if (what == "pause") c["paused"] = true;
        else if (what == "resume") { c["paused"] = false; c["next"] = (double)next_after(c["when"], now_s()); }
        else if (what == "run") { due = c; c["last"] = (double)now_s(); }
        else return "pause, resume, remove oder run.";
        kept.push(c);
      }
      if (!found) return "Diesen Job gibt es nicht.";
      write_json(path(), kept);
    }
    publish();
    if (due.isObj() && fire) fire(due);
    return "";
  }

  // A bot is removed: its jobs go with it. False when they are still on disk.
  bool drop_bot(const std::string &bot) {
    {
      std::lock_guard<std::mutex> lk(routines_mu_);
      const Val all = read_json(path());
      if (!all.isArr()) return !exists(path());
      Val kept = Val::array();
      for (const auto &r : all.asArr())
        if (jstr(r, "bot") != bot) kept.push(r);
      if (kept.size() == all.size()) return true;
      if (!write_json(path(), kept)) return false;
    }
    publish();
    return true;
  }

  static std::string describe_when(const Val &w) {
    static const char *names[] = {"", "Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"};
    if (w.find("every_minutes")) {
      const long n = (long)jnum(w, "every_minutes");
      return n % 60 == 0 ? "alle " + std::to_string(n / 60) + " h" : "alle " + std::to_string(n) + " min";
    }
    if (w.find("once")) return "einmal am " + local_label((int64_t)jnum(w, "once"));
    std::string d;
    if (const Val *days = w.find("days"); days && days->isArr()) {
      if (days->asArr().size() == 7) d = "täglich";
      else if (days->asArr().size() == 5 && days->asArr()[0].num == 1 && days->asArr()[4].num == 5) d = "werktags";
      else for (auto &x : days->asArr()) d += (d.empty() ? "" : ", ") + std::string(names[(int)x.num]);
    }
    return d + " " + jstr(w, "time");
  }

  std::string list_text(const std::string &bot) {
    const Val all = routines();
    std::string out;
    for (auto &r : all.asArr())
      if (jstr(r, "bot") == bot)
        out += "- " + jstr(r, "name") + " (" + jstr(r, "id") + ", " + describe_when(at(r, "when")) +
               (jbool(r, "paused") ? ", pausiert" : "") + "): " + clip(jstr(r, "instruction"), 200, "…") + "\n";
    return out.empty() ? "Kein Job eingerichtet." : out;
  }

private:
  Room &room_;
  std::mutex mu_, routines_mu_;
  std::condition_variable cv_;
  std::map<std::string, std::string> pending_; // card id -> decision ("" while waiting)

  std::string path() const { return room_.cfg.state_dir + "/routines.json"; }

  void publish() {
    Val ev = Val::object();
    ev["routines"] = routines();
    room_.bus.publish("routines", ev);
  }

  static Val days(const std::vector<int> &list) {
    Val a = Val::array();
    for (int d : list) a.push((double)d);
    return a;
  }
  static bool clock_ok(const std::string &t) {
    int h = -1, m = -1;
    return sscanf(t.c_str(), "%d:%d", &h, &m) == 2 && h >= 0 && h < 24 && m >= 0 && m < 60;
  }
  static int64_t parse_local(const std::string &t) {
    std::tm tm{};
    if (sscanf(t.c_str(), "%d-%d-%d %d:%d", &tm.tm_year, &tm.tm_mon, &tm.tm_mday, &tm.tm_hour, &tm.tm_min) != 5 &&
        sscanf(t.c_str(), "%d-%d-%dT%d:%d", &tm.tm_year, &tm.tm_mon, &tm.tm_mday, &tm.tm_hour, &tm.tm_min) != 5)
      return 0;
    tm.tm_year -= 1900;
    tm.tm_mon -= 1;
    tm.tm_isdst = -1;
    return (int64_t)std::mktime(&tm);
  }
  static std::string local_label(int64_t at) {
    std::time_t t = (std::time_t)at;
    std::tm tm{};
    localtime_r(&t, &tm);
    char buf[32];
    strftime(buf, sizeof buf, "%d.%m. %H:%M", &tm);
    return buf;
  }

  // The first time after `from` this routine is due (0: never again).
  static int64_t next_after(const Val &w, int64_t from) {
    if (w.find("every_minutes")) return from + (int64_t)(jnum(w, "every_minutes") * 60);
    if (w.find("once")) return (int64_t)jnum(w, "once") > from ? (int64_t)jnum(w, "once") : 0;
    const Val *days = w.find("days");
    if (!days || !days->isArr()) return 0;
    int h = 0, m = 0;
    sscanf(jstr(w, "time").c_str(), "%d:%d", &h, &m);
    for (int ahead = 0; ahead < 9; ++ahead) {
      std::time_t t = (std::time_t)from;
      std::tm tm{};
      localtime_r(&t, &tm);
      tm.tm_mday += ahead;
      tm.tm_hour = h;
      tm.tm_min = m;
      tm.tm_sec = 0;
      tm.tm_isdst = -1;
      const std::time_t at = std::mktime(&tm);
      std::tm check{};
      localtime_r(&at, &check);
      const int weekday = check.tm_wday == 0 ? 7 : check.tm_wday;
      bool on = false;
      for (auto &d : days->asArr()) on = on || (int)d.num == weekday;
      if (on && at > from) return (int64_t)at;
    }
    return 0;
  }

  void tick() {
    for (;;) {
      std::this_thread::sleep_for(std::chrono::seconds(std::max(1L, envl("MAG_ROOM_ROUTINE_TICK_S", 30))));
      try {
        start_due();
      } catch (const std::exception &e) {
        logf(std::string("assist: tick: ") + e.what());
      }
    }
  }

  // One job per bot and tick; what is due while the bot is at work waits.
  void start_due() {
    std::vector<Val> due;
    std::set<std::string> taken;
    const int64_t now = now_s();
    {
      std::lock_guard<std::mutex> lk(routines_mu_);
      Val all = read_json(path());
      if (!all.isArr()) return;
      bool changed = false;
      for (auto &r : *all.arr) {
        const int64_t next = (int64_t)jnum(r, "next");
        const std::string bot = jstr(r, "bot");
        if (jbool(r, "paused") || next <= 0 || next > now || taken.count(bot) || (busy && busy(bot))) continue;
        if (now - next <= 12 * 3600) {
          due.push_back(r);
          taken.insert(bot);
          r["last"] = (double)now;
        }
        r["next"] = (double)next_after(r["when"], now);
        changed = true;
      }
      if (changed) write_json(path(), all);
    }
    for (auto &r : due) if (fire) fire(r);
    if (!due.empty()) publish();
  }
};

} // namespace mag
