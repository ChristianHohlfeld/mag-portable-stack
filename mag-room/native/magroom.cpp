// MAG room: one process, one owner, several bots, each with a conversation and a VM of its own.
#include "api.hpp"

#include <csignal>

int main() {
  using namespace mag;
  signal(SIGPIPE, SIG_IGN);
  curl_global_init(CURL_GLOBAL_DEFAULT);
  static std::atomic<bool> stop{false};
  struct sigaction sa{};
  sa.sa_handler = [](int) { stop = true; };
  sigaction(SIGTERM, &sa, nullptr);
  sigaction(SIGINT, &sa, nullptr);

  Config cfg = Config::from_env();
  std::unique_ptr<Room> store;
  try {
    store = std::make_unique<Room>(cfg);
  } catch (const std::exception &e) {
    logf(std::string("magroom: not started: ") + e.what());
    return 78;
  }
  Room &room = *store;
  vm::Guests guests(room.cfg);
  auth::Gate gate(room.cfg);
  Push push(room.cfg);
  Idol idol(room);
  Plugins plugins(room);
  // forma (ops/forma) when the stack runs it: connected by itself.
  plugins.seed_stack(env("MAG_ROOM_FORMA_URL"));
  Engine engine(room, guests, plugins);
  engine.imagine = [&idol](const std::string &prompt, int w, int h, const std::string &by, std::string &error, const std::string &then_video) { return idol.imagine(by, prompt, w, h, by, error, then_video); };
  // A bot names a picture as the chat shows it; without a name the newest picture.
  const auto picture = [&room](const std::string &bot, const std::string &name, std::string &error) {
    Val image;
    for (auto &m : room.all(bot))
      if (const Val *atts = m.find("attachments"); atts && atts->isArr())
        for (auto &a : atts->asArr())
          if (jstr(a, "kind") == "image" && (name.empty() || jstr(a, "name") == name || jstr(a, "file") == name)) image = a;
    if (!image.isObj()) error = name.empty() ? "Im Chat ist kein Bild." : "Im Chat gibt es kein Bild " + name + ".";
    return image;
  };
  engine.film = [&idol, picture](const std::string &name, const std::string &prompt, const std::string &by, std::string &error,
                                 int seconds, const std::string &use) {
    if (trim(name).empty()) return idol.film(by, Val(), prompt, by, error, seconds); // words alone, with its sound
    const Val image = picture(by, name, error);
    return image.isObj() ? idol.film(by, image, prompt, by, error, seconds, use) : std::string();
  };
  engine.extend = [&idol](const std::string &name, const std::string &prompt, const std::string &by, std::string &error, int seconds) {
    const Val from = idol.video_to_continue(by, trim(name), error);
    return from.isObj() ? idol.extend(jstr(from, "message"), jstr(from, "file"), prompt, by, error, seconds) : std::string();
  };
  engine.model = [&idol, picture](const std::string &name, const std::string &quality, const std::string &by, std::string &error) {
    const Val image = picture(by, name, error);
    return image.isObj() ? idol.start(by, image, quality, error) : std::string();
  };
  engine.drop_job = [&idol](const Val &m) {
    const Val *job = m.find("model3d");
    return job && !jstr(*job, "job").empty() ? idol.drop(jstr(*job, "job")) : std::string();
  };
  // Approvals and jobs: one that is due is a message of the chat to its bot,
  // answered in a normal turn.
  Assist assist(room);
  engine.assist = &assist;
  assist.busy = [&engine](const std::string &bot) { return engine.busy(bot); };
  assist.fire = [&room, &engine](const Val &routine) {
    if (!room.bot(jstr(routine, "bot")).isObj() || engine.removing(jstr(routine, "bot"))) return;
    Val m = Val::object();
    m["bot"] = jstr(routine, "bot");
    m["from"] = "routine";
    m["role"] = "user";
    m["text"] = "Job »" + jstr(routine, "name") + "«: " + jstr(routine, "instruction");
    m["routine"] = jstr(routine, "id");
    room.add(m);
    engine.on_routine(jstr(routine, "bot"));
  };
  Api api(room, engine, guests, idol, plugins, gate, push, assist);
  // The same terminal callback serves image, video, and photo-to-3D.
  // It reads the STORED card, never a stale worker snapshot.
  const auto generation_finished = [&room, &push](const std::string &id, bool success) {
    Val m;
    if (!room.get(id, m) || !m.find("model3d")) return;
    const Val &m3 = m["model3d"];
    const std::string kind = jstr(m3, "kind");
    // A chained video may be rejected before it gets its own job/message.
    // In that case the surviving image card holds video_error, not an image error.
    const std::string video_error = !success ? jstr(m3, "video_error") : "";
    const std::string label = !video_error.empty() ? "Video"
                            : kind == "image" ? "Bild" : kind == "video" ? "Video"
                            : "3D-Modell";
    const std::string detail = !video_error.empty() ? video_error
                               : jstr(m3, "prompt", jstr(m3, "title", jstr(m3, "source")));
    const std::string preview = clip(detail.empty() ? jstr(m3, "error") : detail, 115, "…");
    push.notify(success ? "job" : "error",
                success ? "Generierung abgeschlossen" : "Generierung fehlgeschlagen",
                label + (preview.empty() ? "" : ": " + preview),
                "gen-" + id, "/?m=" + id);
  };
  idol.on_finished = generation_finished;
  // A notification when an answer took a while (you probably looked away) or failed.
  const int64_t slow_s = 20;
  engine.on_answer = [&](const std::string &bot, const std::string &id, const std::string &text, int64_t seconds, bool failed) {
    if (failed) push.notify("error", bot, text, "error-" + bot, "/?m=" + id);
    else if (seconds >= slow_s) push.notify("run", bot, text, "run-" + bot, "/?m=" + id);
  };
  // A bot that waits for a yes or no should not wait unseen.
  engine.on_approval = [&](const std::string &bot, const std::string &id, const std::string &what) {
    push.notify("approval", bot, "Wartet auf deine Freigabe: " + what, "approval-" + bot, "/?m=" + id);
  };

  const int main_fd = http::listen_on(room.cfg.bind_host, room.cfg.port);
  if (main_fd < 0) {
    logf("magroom: cannot listen on " + room.cfg.bind_host + ":" + std::to_string(room.cfg.port));
    return 1;
  }

  engine.start();
  idol.resume();
  logf("magroom " + api.version() + " on " + room.cfg.bind_host + ":" + std::to_string(room.cfg.port) + ", " +
       std::to_string(room.count()) + " messages");

  auto handler = [&](int fd, http::Request &r) { api.handle(fd, r); };
  // The bridge is how the bot VMs reach the room. Its address belongs to the
  // libvirt network, which may come up after the room (boot) or not exist at
  // all (CI): keep trying, and serve the chat meanwhile.
  std::thread bridge([&] {
    if (room.cfg.bridge_port <= 0) return;
    bool told = false;
    while (!stop) {
      const int fd = http::listen_on(room.cfg.bridge_ip, room.cfg.bridge_port);
      if (fd >= 0) {
        logf("magroom: VM bridge on " + room.cfg.bridge_ip + ":" + std::to_string(room.cfg.bridge_port));
        http::serve(fd, true, handler, stop);
        close(fd);
        return;
      }
      if (!told) logf("magroom: VM bridge " + room.cfg.bridge_ip + ":" + std::to_string(room.cfg.bridge_port) + " not available yet; retrying");
      told = true;
      for (int i = 0; i < 50 && !stop; ++i) usleep(100000);
    }
  });
  http::serve(main_fd, false, handler, stop);
  if (bridge.joinable()) bridge.join();
  engine.shutdown();
  // Connection threads are detached and may still be writing: leave without
  // running static destructors under them.
  _exit(0);
}
