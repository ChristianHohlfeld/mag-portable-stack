// A backup of everything when Chris asks for it in the settings: the room, Gitea and configuration as a restic snapshot
// (mag-backup-chat.service, ops/backup) and a save of every bot VM
// (mag-bot-saves@chat.service, magbot save-all). Both run in the background
// as units of their own; this only starts them and tells how they went.
// The whole system for new hardware is a command on the host
// (ops/backup/system.sh).
#pragma once
#include "vm.hpp"
#include <ctime>

namespace mag::backup {

inline std::string unit_state(const std::string &unit) {
  RunOptions opt;
  opt.timeout_s = 10;
  return trim(mag::run({"systemctl", "is-active", unit}, opt).out);
}
inline bool running() {
  for (const char *unit : {"mag-backup-chat.service", "mag-bot-saves@chat.service"}) {
    const std::string state = unit_state(unit);
    if (state == "activating" || state == "active" || state == "reloading") return true;
  }
  return false;
}
// "" when it started (or was already running), else why not.
inline std::string start(vm::Guests &guests) {
  if (running()) return "";
  const RunResult r = guests.backup(false);
  return r.code == 0 ? "" : "Die Sicherung ließ sich nicht starten: " + clip(trim(r.out), 200);
}
inline Val status() {
  Val v = Val::object();
  v["running"] = running();
  const Val s = read_json(env("MAG_BACKUP_STATUS", "/var/lib/mag-backup/status.json"));
  v["last_success"] = jnum(s, "last_success");
  v["healthy"] = jbool(s, "healthy") && now_s() - (int64_t)jnum(s, "last_success") < 26 * 3600;
  return v;
}

} // namespace mag::backup
