// Photo to 3D (MAG Idol on the MI50) as ordinary room messages.
// A job is one message from "idol": it shows the progress while the worker
// runs and carries the results (GLB, STL, PLY) as attachments afterwards, so
// a 3D result is stored, ordered, reloadable and deletable like any message.
// Deleting the message also deletes the job directory of the worker. `chat`
// names the bot in whose conversation the order was given.
#pragma once
#include "http.hpp"
#include "room.hpp"

#include <functional>
#include <thread>

namespace mag {

class Idol {
public:
  explicit Idol(Room &room) : room_(room) {}
  // A *terminal* media result is stored first; the room then emits Push.
  std::function<void(const std::string &, bool)> on_finished;

  // Starts a job for an image that is already a room file. Returns the id of
  // the 3D message, or "" with `error`.
  // `into`: a message that already stands for the order; it becomes the
  // job's message instead of a new one.
  std::string start(const std::string &chat, const Val &image, const std::string &quality, std::string &error, const std::string &into = "") {
    if (quality != "fast" && quality != "normal" && quality != "high") { error = "Qualität muss fast, normal oder high sein."; return ""; }
    const std::string path = room_.file_path(jstr(image, "file"));
    std::string bytes;
    if (path.empty() || !read_file(path, bytes, 20u << 20) || bytes.size() < 8) { error = "Bild fehlt oder ist größer als 20 MB."; return ""; }
    http::ClientOptions opt = options("POST");
    opt.body = bytes;
    opt.headers.push_back({"Content-Type", "application/octet-stream"});
    opt.timeout_s = 60;
    const auto res = http::fetch(room_.cfg.idol_url + "/api/idol/jobs?quality=" + quality, opt);
    const Val job = jparse(res.body);
    if (res.status != 202 || jstr(job, "id").empty()) {
      error = res.error.empty() ? jstr(job, "error", "3D-Dienst hat den Auftrag abgelehnt.") : "3D-Dienst nicht erreichbar.";
      return "";
    }
    Val m = message(chat), m3 = Val::object();
    m3["job"] = jstr(job, "id");
    m3["state"] = "queued";
    m3["stage"] = "Warteschlange";
    m3["progress"] = 0;
    m3["quality"] = quality;
    m3["source"] = jstr(image, "name");
    m3["image"] = jstr(image, "file"); // the photo it is made from (a room file)
    m["model3d"] = m3;
    std::string id = into;
    if (into.empty() || !room_.update(into, [&](Val &msg) { msg["model3d"] = m3; msg["state"] = "streaming"; })) id = jstr(room_.add(m), "id");
    watch(id, jstr(job, "id"));
    return id;
  }

  // A job of this worker: a model, a picture from words (kind "image") or a
  // video (kind "video").
  static const Val *job_of(const Val &message) {
    const Val *m3 = message.find("model3d");
    const std::string kind = m3 ? jstr(*m3, "kind") : "";
    return m3 && !jstr(*m3, "job").empty() && (kind.empty() || kind == "image" || kind == "video") ? m3 : nullptr;
  }

  // A video with its sound (HyperFlow H3 Flash, a few-step MiniMax H3
  // licensed to Chris personally, on the MI50 in the worker's one queue):
  // 5 or 10 `seconds` of what `prompt` says happens and is heard. A picture
  // of the chat is its first frame or (use "ref") who or what is in it;
  // without one (`image` not an object) the words alone make it. The message
  // is there at once with its place in the line and its progress, and
  // becomes the video, marked as made by AI with MiniMax H3. Returns the
  // message id, or "" with `error`.
  std::string film(const std::string &chat, const Val &image, const std::string &prompt, const std::string &by, std::string &error,
                   int seconds = 5, const std::string &use = "first") {
    std::string bytes;
    if (image.isObj()) {
      const std::string path = room_.file_path(jstr(image, "file"));
      if (path.empty() || !read_file(path, bytes, 20u << 20) || bytes.size() < 8) { error = "Bild fehlt oder ist größer als 20 MB."; return ""; }
    }
    const std::string said = clip(trim(straight_quotes(prompt)), 6000, "");   // H3's own prompts are long
    if (said.empty()) { error = "Was soll im Video geschehen?"; return ""; }
    http::ClientOptions opt = options("POST");
    opt.body = bytes;
    opt.headers.push_back({"Content-Type", "application/octet-stream"});
    opt.timeout_s = 60;
    std::string ask = "/api/idol/videos?prompt=" + url_encode(said) + "&seed=" + std::to_string(random_bytes(2)[0] * 256 + random_bytes(2)[1] + 1);
    ask += "&seconds=" + std::string(seconds < 10 ? "5" : "10") + "&use=" + (use == "ref" ? "ref" : "first");
    const auto res = http::fetch(room_.cfg.idol_url + ask, opt);
    const Val job = jparse(res.body);
    if (res.status != 202 || jstr(job, "id").empty()) {
      error = res.error.empty() ? jstr(job, "error", "Der Videodienst hat den Auftrag abgelehnt.") : "3D-Dienst nicht erreichbar.";
      return "";
    }
    Val m = message(chat), m3 = Val::object();
    m3["kind"] = "video";
    m3["job"] = jstr(job, "id");
    m3["state"] = "queued";
    m3["stage"] = "Warteschlange";
    m3["progress"] = 0;
    m3["prompt"] = said;
    if (image.isObj()) {
      m3["source"] = jstr(image, "name");
      m3["image"] = jstr(image, "file"); // the picture it is made from (a room file)
    }
    m3["model"] = "h3";                 // shown as made by AI with MiniMax H3 (its licence)
    m3["seconds"] = (double)(seconds < 10 ? 5 : 10);
    if (image.isObj() && use == "ref") m3["use"] = "ref";
    m3["by"] = by;
    m["model3d"] = m3;
    const std::string id = jstr(room_.add(m), "id");
    watch(id, jstr(job, "id"));
    return id;
  }

  // Every video of the chat can go on: one H3 made, one that is a
  // continuation already, one Chris uploaded or a bot attached (the owner's
  // "Fortsetzen", a bot's video_generate with `continue`). Its last frame
  // begins a new part of `seconds` that does what `prompt` says, and the new
  // message holds the whole video, joined without a seam (the worker does it,
  // resumable like every video). The new message keeps the directions of every
  // part before it (`story`), so a long chain stays one story, also when
  // earlier messages are deleted.
  //
  // The newest video of the conversation `chat`, or the one of that file name
  // as the chat shows it: {message, file}. Not an object, with `error`, when
  // there is none.
  Val video_to_continue(const std::string &chat, const std::string &name, std::string &error) {
    const std::vector<Val> all = room_.all(chat);
    for (size_t i = all.size(); i-- > 0;)
      for (const auto &a : videos_of(all[i]))
        if (name.empty() || jstr(a, "name") == name || jstr(a, "file") == name) {
          Val found = Val::object();
          found["message"] = jstr(all[i], "id");
          found["file"] = jstr(a, "file");
          return found;
        }
    error = name.empty() ? "Im Chat ist kein fertiges Video." : "Im Chat gibt es kein fertiges Video " + name + ".";
    return Val();
  }

  // `file`: which video of the message, "" for its first.
  std::string extend(const std::string &message_id, const std::string &file, const std::string &prompt, const std::string &by, std::string &error, int seconds = 5) {
    Val before, video;
    if (!room_.get(message_id, before) || !(video = video_of(before, file)).isObj()) { error = "Dieses Video gibt es nicht (mehr)."; return ""; }
    std::string bytes;
    const std::string path = room_.file_path(jstr(video, "file"));
    if (path.empty() || !read_file(path, bytes, 500u << 20) || bytes.size() < 8) { error = "Das Video fehlt oder ist größer als 500 MB."; return ""; }
    const std::string said = clip(trim(straight_quotes(prompt)), 6000, "");   // H3's own prompts are long
    if (said.empty()) { error = "Was soll im nächsten Teil geschehen?"; return ""; }
    const std::vector<std::string> told = story_to(before);
    http::ClientOptions opt = options("POST");
    opt.body = bytes;
    opt.headers.push_back({"Content-Type", "application/octet-stream"});
    opt.timeout_s = 120;
    const std::string ask = "/api/idol/videos?continue=1&prompt=" + url_encode(said) + "&seed=" +
                            std::to_string(random_bytes(2)[0] * 256 + random_bytes(2)[1] + 1) + "&seconds=" + (seconds < 10 ? "5" : "10") + earlier(told);
    const auto res = http::fetch(room_.cfg.idol_url + ask, opt);
    const Val job = jparse(res.body);
    if (res.status != 202 || jstr(job, "id").empty()) {
      error = res.error.empty() ? jstr(job, "error", "Der Videodienst hat den Auftrag abgelehnt.") : "3D-Dienst nicht erreichbar.";
      return "";
    }
    Val m = message(jstr(before, "bot")), m3 = Val::object(), story = Val::array();
    for (const auto &one : told) story.push(one);
    m3["kind"] = "video";
    m3["job"] = jstr(job, "id");
    m3["state"] = "queued";
    m3["stage"] = "Warteschlange";
    m3["progress"] = 0;
    m3["prompt"] = said;
    m3["story"] = story;                   // what happened before, oldest first
    m3["source"] = jstr(video, "name");
    if (const Val *old = before.find("model3d"); old && !jstr(*old, "image").empty()) m3["image"] = jstr(*old, "image");
    m3["continues"] = message_id;          // the video it goes on from
    m3["continues_file"] = jstr(video, "file");
    m3["model"] = "h3";
    m3["seconds"] = (double)(seconds < 10 ? 5 : 10);
    m3["total_seconds"] = length_of(before, path) + (seconds < 10 ? 5 : 10); // the whole joined video
    m3["by"] = by;
    m["model3d"] = m3;
    const std::string id = jstr(room_.add(m), "id");
    watch(id, jstr(job, "id"));
    return id;
  }

  // A suggestion for what happens in a video, for the owner to change before
  // he orders it (the worker's director.py, a model of its own on the CPU): what
  // comes after a video of the chat (`message_id`, `video`: which of its
  // files), another version of a part (`again`), or what a picture (`image`)
  // could do; without any of them a video from words alone. It sees the end of
  // the video and reads the directions of the parts so far, and `wish`, what
  // the owner has written already. Orders nothing. Returns "" with the `text`,
  // or why not, in words.
  std::string suggest(const std::string &message_id, const std::string &video, bool again, const Val &image, int seconds, const std::string &use, const std::string &wish, std::string &text) {
    std::string mode = "picture", file = jstr(image, "file"), shown = use, ask;
    if (!image.isObj() && message_id.empty()) {
      mode = "words";
    } else if (!image.isObj()) {
      Val part;
      if (!room_.get(message_id, part)) return "Video nicht gefunden.";
      mode = "continue";
      if (!again) {
        file = jstr(video_of(part, video), "file");
        ask = earlier(story_to(part));
      } else {
        const Val *m3 = part.find("model3d");
        if (!m3 || jstr(*m3, "kind") != "video") return "Video nicht gefunden.";
        ask = "&instead=" + url_encode(clip(straight_quotes(jstr(*m3, "prompt")), 1500, ""));
        seconds = (int)jnum(*m3, "seconds", 5);
        Val before;
        if (jstr(*m3, "continues").empty()) {
          file = jstr(*m3, "image");
          shown = jstr(*m3, "use", "first");
          mode = file.empty() ? "words" : "picture";
        } else if (room_.get(jstr(*m3, "continues"), before)) {
          file = jstr(video_of(before, jstr(*m3, "continues_file")), "file");
          ask += earlier(story_of(part));
        }
      }
    }
    if (const std::string wanted = trim(straight_quotes(wish)); !wanted.empty()) ask += "&wish=" + url_encode(clip(wanted, 1500, ""));
    http::ClientOptions opt = options("POST");
    if (mode != "words") {
      const std::string path = file.empty() ? "" : room_.file_path(file);
      if (path.empty() || !read_file(path, opt.body, 500u << 20) || opt.body.size() < 8) return "Das Bild oder Video dazu fehlt.";
    }
    opt.headers.push_back({"Content-Type", "application/octet-stream"});
    opt.timeout_s = 540;
    const auto res = http::fetch(room_.cfg.idol_url + "/api/idol/suggest?mode=" + mode + "&seconds=" + (seconds < 10 ? "5" : "10") +
                                     "&use=" + (shown == "ref" ? "ref" : "first") + ask, opt);
    const Val out = jparse(res.body);
    if (res.status == 200 && !(text = trim(straight_quotes(jstr(out, "text")))).empty()) return "";
    return res.error.empty() ? jstr(out, "error", "Es kam kein Vorschlag zustande.") : "Videodienst nicht erreichbar.";
  }

  // A picture from words (FLUX.2 klein on the MI50, in the worker's one
  // queue). The message is there at once with its progress and becomes the
  // picture: an ordinary image of the chat, which the bots see and which can
  // go on to photo to 3D. Returns the message id, or "" with `error`.
  // `then_video`: what should happen in a video made from the picture as
  // soon as it is there (text to video: the picture comes first).
  std::string imagine(const std::string &chat, const std::string &prompt, int width, int height, const std::string &by, std::string &error,
                      const std::string &then_video = "") {
    if (trim(prompt).empty()) { error = "Was soll auf dem Bild sein?"; return ""; }
    http::ClientOptions opt = options("POST");
    Val ask = Val::object();
    ask["prompt"] = clip(trim(prompt), 2000, "");
    ask["width"] = (double)std::max(256, std::min(1536, width));
    ask["height"] = (double)std::max(256, std::min(1536, height));
    ask["seed"] = (double)(random_bytes(2)[0] * 256 + random_bytes(2)[1] + 1);
    opt.body = mj::dump(ask);
    opt.headers.push_back({"Content-Type", "application/json"});
    const auto res = http::fetch(room_.cfg.idol_url + "/api/idol/images", opt);
    const Val job = jparse(res.body);
    if (res.status != 202 || jstr(job, "id").empty()) {
      error = res.error.empty() ? jstr(job, "error", "Der Bilddienst hat den Auftrag abgelehnt.") : "3D-Dienst nicht erreichbar.";
      return "";
    }
    Val m = message(chat), m3 = Val::object();
    m3["kind"] = "image";
    m3["job"] = jstr(job, "id");
    m3["state"] = "queued";
    m3["stage"] = "Warteschlange";
    m3["progress"] = 0;
    m3["prompt"] = jstr(ask, "prompt");
    m3["by"] = by;
    if (!trim(then_video).empty()) m3["then_video"] = clip(trim(then_video), 1500, "");
    m["model3d"] = m3;
    const std::string id = jstr(room_.add(m), "id");
    watch(id, jstr(job, "id"));
    return id;
  }

  // A picture painted for a video (text to video) orders that video once,
  // when it is there; the picture's message notes which video it became.
  void then_video(const std::string &message_id, const Val &png) {
    Val m;
    if (!room_.get(message_id, m) || !m.find("model3d")) return;
    const std::string prompt = jstr(m["model3d"], "then_video");
    if (prompt.empty() || !jstr(m["model3d"], "video").empty()) return;
    std::string error;
    const std::string id = film(jstr(m, "bot"), png, prompt, jstr(m["model3d"], "by", "chris"), error);
    room_.update(message_id, [&](Val &msg) {
      Val &m3 = msg["model3d"];
      m3.obj->erase(std::remove_if(m3.obj->begin(), m3.obj->end(), [](const auto &kv) { return kv.first == "then_video"; }), m3.obj->end());
      if (!id.empty()) m3["video"] = id;
      else m3["video_error"] = error.empty() ? "Das Video wurde abgelehnt." : error;
    });
    // The image succeeded, but the chained video could not even be queued.
    // The intermediate image was intentionally silent: report this terminal
    // follow-up failure on that same card instead of dropping both notices.
    if (id.empty() && on_finished) on_finished(message_id, false);
  }

  // A waiting job one place forwards ("up") or backwards ("down") in the
  // MI50's one line. "" or why not, in words.
  std::string move(const Val &message, const std::string &to) {
    const Val *m3 = job_of(message);
    if (!m3) return "Das ist kein Auftrag der Grafikkarte.";
    if (to != "up" && to != "down") return "Nach vorn oder nach hinten?";
    const auto res = http::fetch(room_.cfg.idol_url + "/api/idol/jobs/" + jstr(*m3, "job") + "/move?to=" + to, options("POST"));
    if (res.status != 200) return res.error.empty() ? jstr(jparse(res.body), "error", "Ließ sich nicht verschieben.") : "3D-Dienst nicht erreichbar.";
    return "";
  }

  void cancel(const Val &message) {
    if (const Val *m3 = job_of(message))
      http::fetch(room_.cfg.idol_url + "/api/idol/jobs/" + jstr(*m3, "job") + "/cancel", options("POST"));
  }

  // A job that failed or was cancelled is taken up again where it stopped:
  // what its finished stages left is still with the worker (after sampling,
  // the splat), so only what did not get done is done. Returns "" or why
  // not, in words.
  // `remesh`: a finished model is made anew from its splat (the mesh stage
  // alone; nothing is sampled again), and takes the place of the old one.
  std::string retry(const Val &message, bool remesh = false) {
    const Val *m3 = job_of(message);
    if (!m3) return "Das ist kein 3D-Auftrag.";
    if (jstr(message, "state") == "streaming") return "Der Auftrag läuft noch.";
    const bool done = jstr(*m3, "state") == "done";
    if (done && !remesh) return "Das Modell ist schon fertig.";
    const std::string job = jstr(*m3, "job");
    const auto res = http::fetch(room_.cfg.idol_url + "/api/idol/jobs/" + job + "/retry" + (done ? "?remesh=1" : ""), options("POST"));
    if (res.status == 404) return "Den 3D-Auftrag gibt es nicht mehr. Bitte das Foto noch einmal schicken.";
    if (res.status != 200) return res.error.empty() ? jstr(jparse(res.body), "error", "Der 3D-Dienst hat abgelehnt.") : "3D-Dienst nicht erreichbar.";
    watch(jstr(message, "id"), job, true);   // it finds the job under way and takes the message along
    return "";
  }

  // The objects of a photo (a room file): the one at a place (x across and
  // y down, 0..1), or with x < 0 every one by itself. `found` gets a mask per
  // object, as large as the photo. Returns "" or why not, in words.
  std::string select(const std::string &file, double x, double y, Val &found) {
    const std::string path = room_.file_path(file);
    std::string bytes;
    if (path.empty() || !read_file(path, bytes, 20u << 20) || bytes.size() < 8) return "Bild fehlt oder ist größer als 20 MB.";
    http::ClientOptions opt = options("POST");
    opt.body = bytes;
    opt.headers.push_back({"Content-Type", "application/octet-stream"});
    opt.timeout_s = 600;
    const std::string at = x < 0 ? "" : "?x=" + std::to_string(std::min(1.0, x)) + "&y=" + std::to_string(std::min(1.0, std::max(0.0, y)));
    const auto res = http::fetch(room_.cfg.idol_url + "/api/idol/select" + at, opt);
    found = jparse(res.body);
    if (res.status != 200 || !found.isObj()) return res.error.empty() ? jstr(found, "error", "Der 3D-Dienst hat abgelehnt.") : "3D-Dienst nicht erreichbar.";
    return "";
  }

  // These messages are gone: remove what the worker keeps for them.
  void forget(const std::vector<Val> &removed) {
    std::vector<std::string> jobs;
    for (const auto &m : removed)
      if (const Val *m3 = job_of(m)) jobs.push_back(jstr(*m3, "job"));
    if (jobs.empty()) return;
    std::thread([this, jobs] { for (const auto &job : jobs) drop(job); }).detach();
  }
  // The same, and only "" when nothing of the job is left with the worker.
  std::string drop(const std::string &job) {
    const auto res = http::fetch(room_.cfg.idol_url + "/api/idol/jobs/" + job, options("DELETE"));
    return res.status == 200 || res.status == 404 ? "" : "Der Auftrag " + job.substr(0, 6) + " der Grafikkarte ließ sich nicht löschen.";
  }
  // The room was emptied: no job has a message any more.
  void purge() {
    std::thread([this] { http::fetch(room_.cfg.idol_url + "/api/idol/purge", options("POST")); }).detach();
  }

  // The room restarted (a deploy, a crash, a reboot); the worker's jobs did
  // not. Every job that was under way is watched again and its message goes
  // on where the job is now. This also brings back a message that an earlier
  // room version declared failed just because the room itself restarted.
  void resume() {
    for (auto &m : room_.all()) {
      // An order whose photo an earlier version was still looking at: it is ordered as it is.
      if (const Val *waiting = m.find("model3d"); waiting && jbool(*waiting, "look", false) && jstr(*waiting, "job").empty() && jstr(m, "state") == "streaming") {
        Val image = Val::object();
        image["file"] = jstr(*waiting, "image");
        image["name"] = jstr(*waiting, "source");
        std::thread([this, id = jstr(m, "id"), chat = jstr(m, "bot"), image, quality = jstr(*waiting, "quality", "normal")] {
          std::string error;
          if (start(chat, image, quality, error, id).empty()) finish(id, "error", error);
        }).detach();
        continue;
      }
      const Val *m3 = job_of(m);
      if (!m3) continue;
      const std::string state = jstr(*m3, "state");
      const bool under_way = jstr(m, "state") == "streaming" || state == "queued" || state == "running";
      const bool written_off = state == "error" && jstr(*m3, "error") == "Dienst neu gestartet";
      if (under_way || written_off) watch(jstr(m, "id"), jstr(*m3, "job"), true);
    }
  }

  bool available() {
    http::ClientOptions opt;
    opt.timeout_s = 3;
    opt.connect_timeout_s = 2;
    return http::fetch(room_.cfg.idol_url + "/api/idol/health", opt).status == 200;
  }

  // The finished videos of a message, whoever made them.
  static std::vector<Val> videos_of(const Val &m) {
    std::vector<Val> out;
    if (jstr(m, "state") == "streaming") return out;
    if (const Val *atts = m.find("attachments"); atts && atts->isArr())
      for (const auto &a : atts->asArr())
        if (jstr(a, "kind") == "video") out.push_back(a);
    return out;
  }

private:
  Room &room_;

  static Val video_of(const Val &m, const std::string &file) {
    for (const auto &a : videos_of(m))
      if (file.empty() || jstr(a, "file") == file) return a;
    return Val();
  }
  // The empty message of an order, in the conversation it belongs to.
  static Val message(const std::string &chat) {
    Val m = Val::object();
    m["bot"] = chat;
    m["from"] = "idol";
    m["role"] = "service";
    m["state"] = "streaming";
    m["text"] = "";
    m["attachments"] = Val::array();
    return m;
  }
  // The directions of every part before this one, oldest first. A part from
  // before they were kept with it is followed back through the chat.
  std::vector<std::string> story_of(const Val &part) {
    std::vector<std::string> told;
    const Val *m3 = part.find("model3d");
    if (!m3 || jstr(*m3, "kind") != "video") return told;
    if (const Val *kept = m3->find("story"); kept && kept->isArr()) {
      for (const auto &one : kept->asArr()) told.push_back(straight_quotes(one.asStr()));
      return told;
    }
    Val before;
    const std::string from = jstr(*m3, "continues");
    if (!from.empty() && from < jstr(part, "id") && room_.get(from, before)) return story_to(before);
    return told;
  }
  // ... with this part's own.
  std::vector<std::string> story_to(const Val &part) {
    std::vector<std::string> told = story_of(part);
    if (const Val *m3 = part.find("model3d"); m3 && jstr(*m3, "kind") == "video")
      if (const std::string own = trim(straight_quotes(jstr(*m3, "prompt"))); !own.empty()) told.push_back(own);
    return told;
  }
  // The story for the worker: how it began (who is in it, how it looks) and
  // the parts right before the new one.
  static std::string earlier(const std::vector<std::string> &told) {
    std::string ask;
    for (size_t i = 0; i < told.size(); ++i)
      if (i == 0 || i + 5 >= told.size()) ask += "&earlier=" + url_encode(clip(told[i], 1500, ""));
    return ask;
  }
  // How long a video is, in seconds: what its message says, else its file.
  static double length_of(const Val &m, const std::string &path) {
    if (const Val *m3 = m.find("model3d"); m3 && jstr(*m3, "kind") == "video")
      return jnum(*m3, "total_seconds") > 0 ? jnum(*m3, "total_seconds") : jnum(*m3, "seconds", 5);
    RunOptions opt;
    opt.timeout_s = 20;
    return std::round(std::max(0.0, atof(run({"ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path}, opt).out.c_str())));
  }

  static http::ClientOptions options(const std::string &method) {
    http::ClientOptions opt;
    opt.method = method;
    opt.timeout_s = 20;
    opt.connect_timeout_s = 3;
    opt.headers.push_back({"X-Mag-Idol-UI", "1"});
    return opt;
  }

  // Streams one result file of the worker into the room's file store.
  Val fetch_result(const std::string &job, const std::string &remote, const std::string &name) {
    const std::string tmp = room_.cfg.state_dir + "/uploads/idol-" + random_hex(8);
    const int fd = open(tmp.c_str(), O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC, 0640);
    if (fd < 0) return Val();
    http::ClientOptions opt = options("GET");
    opt.timeout_s = 600;
    bool ok = true;
    opt.on_data = [&](const char *data, size_t n) {
      ok = ok && http::write_file_all(fd, data, n);
      return ok;
    };
    const auto res = http::fetch(room_.cfg.idol_url + "/api/idol/jobs/" + job + "/" + remote, opt);
    close(fd);
    if (!ok || res.status != 200 || !res.error.empty()) { unlink(tmp.c_str()); return Val(); }
    return room_.adopt_file(tmp, name, "idol");
  }

  // Follows one job of the worker and mirrors it into its message.
  // `picked_up`: the room is taking a job up again after its own restart.
  void watch(const std::string &message_id, const std::string &job, bool picked_up = false) {
    std::thread([this, message_id, job, picked_up] {
      std::string last;
      int failures = 0;
      bool revive = picked_up;
      for (;;) {
        std::this_thread::sleep_for(std::chrono::milliseconds(picked_up && last.empty() && !failures ? 200 : 1500));
        Val m;
        if (!room_.get(message_id, m)) return; // deleted: forget() cleans up
        http::ClientOptions opt = options("GET");
        opt.timeout_s = 5;
        const auto res = http::fetch(room_.cfg.idol_url + "/api/idol/jobs/" + job, opt);
        const Val st = jparse(res.body);
        if (res.status == 404) {
          // The worker has no such job (any more). A message that was already
          // written off stays as it was.
          if (jstr(m, "state") == "streaming") finish(message_id, "error", "Der 3D-Auftrag existiert nicht mehr.");
          return;
        }
        if (res.status != 200 || !st.isObj()) {
          // The worker is restarting or briefly away: its jobs are on disk
          // and go on, so the message waits with it. Half an hour of silence
          // is a real failure.
          if (++failures == 8 && jstr(m, "state") == "streaming")
            room_.update(message_id, [&](Val &msg) { msg["model3d"]["stage"] = "Wartet auf den 3D-Dienst"; }, false);
          if (failures > 1200) {
            if (jstr(m, "state") == "streaming") finish(message_id, "error", "3D-Dienst antwortet nicht mehr.");
            return;
          }
          continue;
        }
        failures = 0;
        const std::string state = jstr(st, "state");
        if (revive) {
          revive = false;
          const bool alive = state == "queued" || state == "running" || state == "done";
          if (!alive && jstr(m, "state") != "streaming") return; // it really ended back then
          if (alive)
            room_.update(message_id, [&](Val &msg) {
              msg["state"] = "streaming";
              Val &m3 = msg["model3d"];
              m3["state"] = state == "done" ? "running" : state;
              m3["resumed"] = true; // shown as "fortgesetzt"
              m3.obj->erase(std::remove_if(m3.obj->begin(), m3.obj->end(), [](const auto &kv) { return kv.first == "error"; }), m3.obj->end());
            });
        }
        const std::string now = state + "|" + jstr(st, "stage") + "|" + std::to_string((int)jnum(st, "phase")) + "|" +
                                std::to_string((int)jnum(st, "step")) + "|" + std::to_string((int)jnum(st, "ahead"));
        if (now != last && (state == "queued" || state == "running")) {
          last = now;
          // What the worker reports, as it reports it: the phase of the
          // pipeline (k of n, with its name), the sampler's step counter and
          // the sampler's own estimate of the time left.
          room_.update(message_id, [&](Val &msg) {
            Val &m3 = msg["model3d"];
            m3["state"] = state;
            m3["stage"] = jstr(st, "stage");
            m3["phase"] = jnum(st, "phase");
            m3["phases"] = jnum(st, "phases");
            m3["step"] = jnum(st, "step");
            m3["steps"] = jnum(st, "total_steps", 50);
            m3["progress"] = jnum(st, "progress");
            m3["started"] = jnum(st, "started");
            m3["eta"] = jnum(st, "eta");
            m3["eta_at"] = (double)now_s();
            m3["ahead"] = state == "queued" ? jnum(st, "ahead") : 0; // jobs before it on the card
            if (jnum(st, "resumed") > 0) m3["resumed"] = true; // the worker took it up again after its own restart
          }, false);
        }
        if (state == "done" && jstr(m["model3d"], "kind") == "video") {
          Val mp4 = fetch_result(job, "video.mp4", "video-" + job.substr(0, 6) + ".mp4");
          if (!mp4.isObj()) { finish(message_id, "error", "Das Video konnte nicht übernommen werden."); return; }
          room_.update(message_id, [&](Val &msg) {
            Val atts = Val::array();
            atts.push(mp4);
            msg["attachments"] = atts;
            msg["state"] = "done";
            msg["text"] = "Video: " + jstr(msg["model3d"], "prompt", jstr(msg["model3d"], "source"));
            Val &m3 = msg["model3d"];
            m3["state"] = "done";
            m3["stage"] = "Fertig";
            m3["progress"] = 1;
            if (jnum(st, "started") > 0 && jnum(st, "finished") >= jnum(st, "started")) m3["took"] = jnum(st, "finished") - jnum(st, "started");
          });
          if (on_finished) on_finished(message_id, true);
          return;
        }
        if (state == "done" && jstr(m["model3d"], "kind") == "image") {
          Val png = fetch_result(job, "image.png", "bild-" + job.substr(0, 6) + ".png");
          if (!png.isObj()) { finish(message_id, "error", "Das Bild konnte nicht übernommen werden."); return; }
          room_.update(message_id, [&](Val &msg) {
            Val atts = Val::array();
            atts.push(png);
            msg["attachments"] = atts;
            msg["state"] = "done";
            msg["text"] = "Bild: " + jstr(msg["model3d"], "prompt");
            Val &m3 = msg["model3d"];
            m3["state"] = "done";
            m3["stage"] = "Fertig";
            m3["progress"] = 1;
            if (jnum(st, "started") > 0 && jnum(st, "finished") >= jnum(st, "started")) m3["took"] = jnum(st, "finished") - jnum(st, "started");
          });
          // The intermediate image for a chained video is not the
          // final delivery; notify once the video itself is ready.
          if (jstr(m["model3d"], "then_video").empty() && on_finished)
            on_finished(message_id, true);
          then_video(message_id, png);
          return;
        }
        if (state == "done") {
          room_.update(message_id, [&](Val &msg) { msg["model3d"]["stage"] = "Ergebnisse werden übernommen"; }, false);
          const std::string base = "3d-" + job.substr(0, 6);
          Val glb = fetch_result(job, "mesh.glb", base + ".glb");
          Val stl = fetch_result(job, "mesh.stl", base + ".stl");
          Val ply = fetch_result(job, "splat.ply", base + ".ply");
          if (!glb.isObj()) { finish(message_id, "error", "Das 3D-Modell konnte nicht übernommen werden."); return; }
          room_.update(message_id, [&](Val &msg) {
            Val atts = Val::array();
            atts.push(glb);
            if (stl.isObj()) atts.push(stl);
            if (ply.isObj()) atts.push(ply);
            msg["attachments"] = atts;
            msg["state"] = "done";
            msg["text"] = "3D-Modell";
            Val &m3 = msg["model3d"];
            m3["state"] = "done";
            m3["stage"] = "Fertig";
            m3["progress"] = 1;
            m3["glb"] = jstr(glb, "file");
            if (jnum(st, "started") > 0 && jnum(st, "finished") >= jnum(st, "started")) m3["took"] = jnum(st, "finished") - jnum(st, "started");
          });
          if (on_finished) on_finished(message_id, true);
          return;
        }
        if (state == "error" || state == "cancelled") {
          finish(message_id, state, jstr(st, "error", state == "cancelled" ? "Abgebrochen" : "Fehler"));
          return;
        }
      }
    }).detach();
  }

  void finish(const std::string &message_id, const std::string &state, const std::string &error) {
    room_.update(message_id, [&](Val &msg) {
      msg["state"] = state == "cancelled" ? "stopped" : "error";
      Val &m3 = msg["model3d"];
      m3["state"] = state;
      m3["error"] = error;
      m3["stage"] = state == "cancelled" ? "Abgebrochen" : "Fehler";
    });
    if (state == "error" && on_finished) on_finished(message_id, false);
  }
};

} // namespace mag
