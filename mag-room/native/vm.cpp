// Native, ownership-checked libvirt lifecycle using the existing warm golden
// image.
#include "common.hpp"
#include "bot_context.hpp" // generated from bot_context.md
#include "gitea_account.hpp"
#include <grp.h>
#include <iomanip>
#include <regex>
#include <sys/file.h>
#include <sys/stat.h>
#include <sys/statvfs.h>
using namespace mag;
static fs::path root = env("MAGBOT_ROOT", "/var/lib/libvirt/images/magbot");
static std::string valid(const std::string &n) {
  if (!std::regex_match(n, std::regex("[a-z][a-z0-9-]{0,31}")) ||
      n.back() == '-')
    throw std::runtime_error("Invalid bot ID");
  return n;
}
// The CPUs of the VMs and their copies: never the model's. The environment,
// else the host's hardware plan (ops/hardware), else the reference host's.
static std::string vm_cpus() {
  const std::regex list("[0-9]+(-[0-9]+)?(,[0-9]+(-[0-9]+)?)*");
  if (const std::string e = env("MAG_VM_CPUSET", ""); std::regex_match(e, list)) return e;
  std::ifstream in(env("MAG_HARDWARE_ENV", "/etc/mag-stack/hardware.env"));
  for (std::string line; std::getline(in, line);)
    if (line.rfind("MAG_VM_CPUSET=", 0) == 0 && std::regex_match(line.substr(14), list)) return line.substr(14);
  return "28-55";
}
static std::string domain(const std::string &n) { return "magbot-" + valid(n); }
static fs::path dir(const std::string &n) {
  auto d = root / "bots" / valid(n);
  if (fs::is_symlink(root) || fs::is_symlink(root / "bots") ||
      fs::is_symlink(d) || fs::is_symlink(d / "metadata.json"))
    throw std::runtime_error("Unsafe registry symlink");
  return d;
}
static std::string virsh(const std::vector<std::string> &a, int t = 30) {
  std::vector<std::string> v{"/usr/bin/virsh", "-c", "qemu:///system"};
  v.insert(v.end(), a.begin(), a.end());
  return checked(v, t);
}
// Is the domain defined? An error of libvirt is an error here, never a "no":
// disks are deleted on this answer.
static bool exists(const std::string &n) {
  std::istringstream names(virsh({"list", "--all", "--name"}, 20));
  for (std::string line; std::getline(names, line);)
    if (trim(line) == domain(n)) return true;
  return false;
}
static Val marker(const std::string &n) {
  auto v = json(read(dir(n) / "metadata.json"));
  if (str(v, "id") != n || str(v, "domain") != domain(n))
    throw std::runtime_error("Registry ownership mismatch");
  return v;
}
static std::vector<Val> registry() {
  std::vector<Val> rows;
  if (!fs::exists(root / "bots"))
    return rows;
  for (auto &e : fs::directory_iterator(root / "bots")) {
    if (fs::is_symlink(e))
      throw std::runtime_error("Unsafe registry entry");
    if (fs::exists(e.path() / "metadata.json"))
      rows.push_back(marker(e.path().filename()));
  }
  std::sort(rows.begin(), rows.end(), [](const Val &a, const Val &b) {
    return str(a, "id") < str(b, "id");
  });
  return rows;
}
static Val cfg() {
  Val v = Val::object();
  for (auto p : std::vector<std::pair<std::string, double>>{
           {"max_bots", 4},
           {"max_total_vcpus", 8},
           {"max_total_ram_gib", 96},
           {"min_host_available_ram_gib", 64},
           {"min_host_free_disk_gib", 100},
           {"max_host_load_per_cpu", .75},
           {"default_vcpus", 2},
           {"default_ram_gib", 16},
           {"default_disk_gib", 20},
           {"max_bot_vcpus", 4},
           {"max_bot_ram_gib", 24},
           {"max_bot_disk_gib", 32},
           {"disk_bytes_sec", 40000000},
           {"disk_iops_sec", 400}})
    v[p.first] = p.second;
  v["network"] = "default";
  v["base_url"] = "";
  fs::path p = env("MAGBOT_CONFIG", "/etc/magbot/config.json");
  if (fs::exists(p)) {
    auto loaded = json(read(p));
    for (auto &[k, val] : *loaded.obj) {
      if (!v.find(k))
        throw std::runtime_error("Unknown VM configuration: " + k);
      v[k] = val;
    }
  }
  for (auto &[k, val] : *v.obj)
    if (k != "network" && k != "base_url" &&
        (val.type != Val::NUM || val.asNum() <= 0))
      throw std::runtime_error("Invalid VM configuration: " + k);
  if (!std::regex_match(str(v, "network"), std::regex("[A-Za-z0-9_.-]+")))
    throw std::runtime_error("Invalid network");
  return v;
}
static Val qga(const std::string &n, Val command, int timeout = 10) {
  auto v = json(virsh({"qemu-agent-command", domain(n), mj::dump(command),
                       "--timeout", std::to_string(timeout)},
                      timeout + 5));
  if (v.find("error"))
    throw std::runtime_error(mj::dump(*v.find("error")));
  if (!v.find("return"))
    throw std::runtime_error("Invalid guest agent reply");
  return *v.find("return");
}
static volatile sig_atomic_t payload_cancelled = 0;
static void stop_guest_group(const std::string &n, long pid, const char *signal) {
  // Only invoked for setsid guest payloads. No host PIDs are signalled.
  Val sig = Val::object(), arg = Val::object(), av = Val::array();
  sig["execute"] = "guest-exec";
  arg["path"] = "/bin/kill";
  av.push(signal); av.push("--"); av.push("-" + std::to_string(pid));
  arg["arg"] = av; sig["arguments"] = arg;
  try { qga(n, sig, 3); } catch (...) {}
}
static Result guest(const std::string &n, const std::vector<std::string> &argv,
                     int seconds = 120, bool cancelable = false) {
  Val cmd = Val::object();
  cmd["execute"] = "guest-exec";
  Val args = Val::object();
  args["path"] = argv.at(0);
  args["capture-output"] = true;
  Val av = Val::array();
  for (size_t i = 1; i < argv.size(); ++i)
    av.push(argv[i]);
  args["arg"] = av;
  cmd["arguments"] = args;
  long pid = num(qga(n, cmd), "pid");
  auto end = std::chrono::steady_clock::now() + std::chrono::seconds(seconds);
  while (std::chrono::steady_clock::now() < end) {
    if (cancelable && payload_cancelled) {
      stop_guest_group(n, pid, "-TERM");
      throw std::runtime_error("Abgebrochen (Stop)");
    }
    Val q = Val::object();
    q["execute"] = "guest-exec-status";
    Val a = Val::object();
    a["pid"] = pid;
    q["arguments"] = a;
    Val st;
    try { st = qga(n, q); }
    catch (...) {
      if (cancelable && payload_cancelled) {
        // A host SIGTERM can interrupt a virsh status request. Kill the
        // still-running guest process group through a fresh QGA request.
        stop_guest_group(n, pid, "-KILL");
        throw std::runtime_error("Abgebrochen (Stop)");
      }
      throw;
    }
    auto exited = st.find("exited");
    if (exited && exited->asBool())
      return {(int)num(st, "exitcode", 1),
              unbase64(str(st, "out-data")) + unbase64(str(st, "err-data"))};
    std::this_thread::sleep_for(std::chrono::milliseconds(100));
  }
  if (cancelable) stop_guest_group(n, pid, "-KILL");
  throw std::runtime_error("Guest command timed out");
}

// Large guest payload transport. qemu-guest-agent receives 24 KiB chunks, never
// an enormous argv/QGA JSON argument. The stage is created by guest user bot
// with mode 0600 and removed after dispatch. No host shell access is exposed.
static std::string base64(const std::string &in);

static void payload_signal(int) { payload_cancelled = 1; }

static std::string from_stdin(size_t limit = 32u * 1024 * 1024) {
  std::string data;
  char b[16384];
  while (std::cin) {
    std::cin.read(b, sizeof b);
    auto n = std::cin.gcount();
    if (n <= 0) break;
    if (data.size() + (size_t)n > limit)
      throw std::runtime_error("Guest input exceeds 32 MiB; split into append_file calls");
    data.append(b, (size_t)n);
  }
  if (std::cin.bad()) throw std::runtime_error("Failed to read guest payload from stdin");
  return data;
}

static void stage_payload(const std::string &n, const std::string &file,
                          const std::string &data) {
  Val cmd = Val::object(), args = Val::object();
  cmd["execute"] = "guest-file-open";
  args["path"] = file; args["mode"] = "w";
  cmd["arguments"] = args;
  Val opened = qga(n, cmd);
  long handle = opened.type == Val::NUM ? (long)opened.asNum() : num(opened, "handle", -1);
  if (handle < 0) throw std::runtime_error("Guest file-open returned no handle");
  try {
    size_t at = 0;
    while (at < data.size()) {
      if (payload_cancelled) throw std::runtime_error("Abgebrochen (Stop)");
      const size_t count = std::min<size_t>(24576, data.size() - at);
      cmd = Val::object(); args = Val::object();
      cmd["execute"] = "guest-file-write";
      args["handle"] = handle;
      args["buf-b64"] = base64(data.substr(at, count));
      cmd["arguments"] = args;
      long written = num(qga(n, cmd), "count", -1);
      if (written <= 0 || (size_t)written > count)
        throw std::runtime_error("Guest file-write incomplete");
      at += (size_t)written;
    }
    cmd = Val::object(); args = Val::object();
    cmd["execute"] = "guest-file-flush"; args["handle"] = handle; cmd["arguments"] = args;
    qga(n, cmd);
  } catch (...) {
    cmd = Val::object(); args = Val::object();
    cmd["execute"] = "guest-file-close"; args["handle"] = handle; cmd["arguments"] = args;
    try { qga(n, cmd); } catch (...) {}
    throw;
  }
  cmd = Val::object(); args = Val::object();
  cmd["execute"] = "guest-file-close"; args["handle"] = handle; cmd["arguments"] = args;
  qga(n, cmd);
}

// Executed as unprivileged bot. Its HOME is /home/bot; only the private VM
// home can be written. A temp sibling + fsync + replace makes append atomic.
static const char *ATOMIC_FILE_PY = R"MAGPY(import os,sys,tempfile,shutil,stat
src,path,mode=sys.argv[1:]
home=os.path.realpath(os.path.expanduser("~"))
if not path: raise ValueError("empty target")
if not os.path.isabs(path): path=os.path.join(home,path)
path=os.path.realpath(path)
if path==home or not path.startswith(home+os.sep): raise ValueError("target outside bot home")
parent=os.path.dirname(path)
os.makedirs(parent,mode=0o700,exist_ok=True)
fd,tmp=tempfile.mkstemp(prefix=".mag-write-",dir=parent)
try:
    with os.fdopen(fd,"wb") as output:
        if mode=="--append" and os.path.exists(path):
            with open(path,"rb") as old: shutil.copyfileobj(old,output,1024*1024)
        with open(src,"rb") as data: shutil.copyfileobj(data,output,1024*1024)
        output.flush()
        os.fsync(output.fileno())
    if os.path.exists(path): os.chmod(tmp,stat.S_IMODE(os.stat(path).st_mode))
    os.replace(tmp,path)
    dfd=os.open(parent,os.O_DIRECTORY|os.O_RDONLY)
    try: os.fsync(dfd)
    finally: os.close(dfd)
    print("saved",path,os.path.getsize(path),"bytes")
finally:
    if os.path.exists(tmp): os.unlink(tmp)
)MAGPY";

static Result guest_payload(const std::string &n, const std::string &data,
                            const std::string &target = "",
                            const std::string &mode = "", int seconds = 120) {
  payload_cancelled = 0;
  struct sigaction sa{}, old{};
  sa.sa_handler = payload_signal;
  sigemptyset(&sa.sa_mask);
  sigaction(SIGTERM, &sa, &old);
  std::string staged;
  try {
    auto mk = guest(n, {"/usr/sbin/runuser", "-u", "bot", "--", "/usr/bin/mktemp",
                        "/home/bot/.mag-input-XXXXXXXX"}, 15);
    if (mk.code || !std::regex_match(trim(mk.out),
                      std::regex("/home/bot/\\.mag-input-[A-Za-z0-9]+")))
      throw std::runtime_error("Cannot create secure guest staging file");
    staged = trim(mk.out);
    stage_payload(n, staged, data);
    if (payload_cancelled) throw std::runtime_error("Abgebrochen (Stop)");
    Result result;
    if (mode.empty()) {
      const std::string log = "/home/bot/.mag-shell/" + randomhex() + ".log";
      // Full output stays in the guest; send a bounded preview and a clear
      // pointer. This avoids QGA capture-output and model-context overflow.
      const std::string shell = R"MAGSH(
cd /home/bot || exit 1
export PLAYWRIGHT_BROWSERS_PATH=/opt/magbot/browsers
umask 077
mkdir -p /home/bot/.mag-shell
bash -l "$1" > "$2" 2>&1
rc=$?
bytes=$(wc -c < "$2")
printf '[Full output: %s (%s bytes)]\n' "$2" "$bytes"
head -c 32000 "$2"
if [ "$bytes" -gt 32000 ]; then printf '\n[preview truncated; full log in guest file]\n'; fi
exit "$rc"
)MAGSH";
      result = guest(n, {"/usr/bin/setsid", "/usr/sbin/runuser", "-u", "bot",
                         "--", "/bin/bash", "-c", shell, "mag-shell", staged, log},
                     seconds, true);
    } else {
      result = guest(n, {"/usr/bin/setsid", "/usr/sbin/runuser", "-u", "bot",
                         "--", "/usr/bin/python3", "-c", ATOMIC_FILE_PY,
                         staged, target, mode}, seconds, true);
    }
    try { guest(n, {"/bin/rm", "-f", "--", staged}, 10); } catch (...) {}
    sigaction(SIGTERM, &old, nullptr);
    return result;
  } catch (...) {
    if (!staged.empty()) {
      try { guest(n, {"/bin/rm", "-f", "--", staged}, 10); } catch (...) {}
    }
    sigaction(SIGTERM, &old, nullptr);
    throw;
  }
}

// Live variant of the shell payload: the command's output is written to a
// guest log and relayed here in small increments while it runs, so the room
// can show real output and runtime. Control lines start with 0x1e. Returns
// the command's exit code (124 on timeout, 130 when cancelled).
static int guest_live(const std::string &n, const std::string &data, int seconds) {
  payload_cancelled = 0;
  struct sigaction sa{}, old{};
  sa.sa_handler = payload_signal;
  sigemptyset(&sa.sa_mask);
  sigaction(SIGTERM, &sa, &old);
  std::string staged;
  long handle = -1;
  auto file_cmd = [&](const char *name, Val args) {
    Val cmd = Val::object();
    cmd["execute"] = name;
    cmd["arguments"] = args;
    return qga(n, cmd, 5);
  };
  auto close_log = [&] {
    if (handle < 0) return;
    Val a = Val::object();
    a["handle"] = handle;
    try { file_cmd("guest-file-close", a); } catch (...) {}
    handle = -1;
  };
  int code = 1;
  try {
    auto mk = guest(n, {"/usr/sbin/runuser", "-u", "bot", "--", "/usr/bin/mktemp",
                        "/home/bot/.mag-input-XXXXXXXX"}, 15);
    if (mk.code || !std::regex_match(trim(mk.out),
                      std::regex("/home/bot/\\.mag-input-[A-Za-z0-9]+")))
      throw std::runtime_error("Cannot create secure guest staging file");
    staged = trim(mk.out);
    stage_payload(n, staged, data);
    if (payload_cancelled) throw std::runtime_error("Abgebrochen (Stop)");
    const std::string log = "/home/bot/.mag-shell/" + randomhex() + ".log";
    const std::string shell = R"MAGSH(
cd /home/bot || exit 1
export PLAYWRIGHT_BROWSERS_PATH=/opt/magbot/browsers
umask 077
mkdir -p /home/bot/.mag-shell
: > "$2"
exec bash -l "$1" > "$2" 2>&1
)MAGSH";
    Val cmd = Val::object(), args = Val::object(), av = Val::array();
    cmd["execute"] = "guest-exec";
    args["path"] = "/usr/bin/setsid";
    for (const char *a : {"/usr/sbin/runuser", "-u", "bot", "--", "/bin/bash", "-c"}) av.push(a);
    av.push(shell); av.push("mag-shell"); av.push(staged); av.push(log);
    args["arg"] = av;
    args["capture-output"] = false;
    cmd["arguments"] = args;
    const long pid = num(qga(n, cmd), "pid");
    const size_t limit = 2u * 1024 * 1024;
    size_t offset = 0;
    bool capped = false;
    // Relays what the log gained since the last call. Seeking first also
    // clears the sticky EOF of the guest agent's FILE handle.
    auto relay = [&](bool final_pass) {
      for (int rounds = 0; rounds < (final_pass ? 400 : 4); ++rounds) {
        if (handle < 0) {
          Val a = Val::object();
          a["path"] = log; a["mode"] = "r";
          try {
            Val opened = file_cmd("guest-file-open", a);
            handle = opened.type == Val::NUM ? (long)opened.asNum() : num(opened, "handle", -1);
          } catch (...) { return; }
          if (handle < 0) return;
        }
        Val seek = Val::object();
        seek["handle"] = handle; seek["offset"] = (double)offset; seek["whence"] = 0;
        Val rd = Val::object();
        rd["handle"] = handle; rd["count"] = 49152;
        Val got;
        try { file_cmd("guest-file-seek", seek); got = file_cmd("guest-file-read", rd); }
        catch (...) { close_log(); return; }
        std::string chunk = unbase64(str(got, "buf-b64"));
        if (chunk.empty()) return;
        offset += chunk.size();
        if (!capped) {
          if (offset > limit) {
            capped = true;
            std::cout << "\n[Ausgabe sehr lang; der Rest steht nur im Log der VM]\n";
          } else {
            // Guest output is data. It may not manufacture our control records.
            // The original bytes remain in the guest log.
            std::replace(chunk.begin(), chunk.end(), '\x1e', '?');
            std::cout << chunk;
          }
          std::cout.flush();
        }
        if (chunk.size() < 49152) return;
      }
    };
    const auto end = std::chrono::steady_clock::now() + std::chrono::seconds(seconds);
    bool exited = false, timed_out = false;
    int ticks = 0;
    while (!exited) {
      if (payload_cancelled) {
        stop_guest_group(n, pid, "-TERM");
        relay(true);
        std::cout << "\x1e" "cancelled\n";
        code = 130;
        break;
      }
      if (std::chrono::steady_clock::now() >= end) {
        stop_guest_group(n, pid, "-KILL");
        timed_out = true;
        code = 124;
        break;
      }
      Val q = Val::object(), a = Val::object();
      q["execute"] = "guest-exec-status";
      a["pid"] = pid;
      q["arguments"] = a;
      Val st;
      try { st = qga(n, q); }
      catch (...) {
        if (payload_cancelled) continue; // handled at the top of the loop
        throw;
      }
      auto done = st.find("exited");
      if (done && done->asBool()) {
        code = (int)num(st, "exitcode", 1);
        exited = true;
        break;
      }
      if (++ticks % 2 == 0) relay(false);
      std::this_thread::sleep_for(std::chrono::milliseconds(200));
    }
    if (exited || timed_out) relay(true);
    if (timed_out) std::cout << "\x1e" "timeout " << seconds << "\n";
    std::cout << "\x1e" "log " << log << " " << offset << "\n";
    std::cout.flush();
    close_log();
    try { guest(n, {"/bin/rm", "-f", "--", staged}, 10); } catch (...) {}
    sigaction(SIGTERM, &old, nullptr);
    return code;
  } catch (...) {
    close_log();
    if (!staged.empty()) {
      try { guest(n, {"/bin/rm", "-f", "--", staged}, 10); } catch (...) {}
    }
    sigaction(SIGTERM, &old, nullptr);
    throw;
  }
}

static std::string state(const std::string &n) {
  try {
    auto s = trim(virsh({"domstate", domain(n)}, 10));
    if (s != "running")
      return "stopped";
    auto r = guest(n, {"/usr/bin/test", "-f", "/var/lib/magbot/ready"}, 8);
    return r.code == 0 ? "ready" : "booting";
  } catch (...) {
    return "booting";
  }
}
static void admission(const Val &c, const std::vector<Val> &rows, int cpu,
                      int ram, int disk, bool memory = true) {
  if (cpu < 1 || ram < 2 || disk < 12)
    throw std::runtime_error("Minimum VM size: 1 CPU, 2 GiB RAM, 12 GiB disk");
  if (cpu > num(c, "max_bot_vcpus") || ram > num(c, "max_bot_ram_gib") ||
      disk > num(c, "max_bot_disk_gib"))
    throw std::runtime_error("Per-VM resource limit");
  long cpus = cpu, rams = ram, disks = disk;
  for (auto &r : rows) {
    cpus += num(r, "vcpus");
    rams += num(r, "ram_gib");
    disks += num(r, "disk_gib");
  }
  if ((long)rows.size() >= num(c, "max_bots") ||
      cpus > num(c, "max_total_vcpus") || rams > num(c, "max_total_ram_gib"))
    throw std::runtime_error("VM admission budget exceeded");
  unsigned long long available = 0;
  std::istringstream mem(read("/proc/meminfo"));
  std::string line;
  while (std::getline(mem, line))
    if (line.rfind("MemAvailable:", 0) == 0)
      available = std::stoull(line.substr(13)) * 1024ULL;
  constexpr uint64_t G = 1024ULL * 1024 * 1024;
  if (memory && available < (ram + num(c, "min_host_available_ram_gib")) * G)
    throw std::runtime_error("Host memory reserve");
  struct statvfs st {};
  if (statvfs(root.c_str(), &st))
    throw std::runtime_error("Disk check failed");
  const uint64_t free_bytes = (uint64_t)st.f_bavail * st.f_frsize;
  const long reserve = num(c, "min_host_free_disk_gib");
  if (free_bytes < (disks + reserve) * G)
    throw std::runtime_error("Host disk reserve: " + std::to_string(free_bytes / G) +
        " GiB frei, " + std::to_string(disks + reserve) + " GiB benötigt (" +
        std::to_string(disks) + " GiB VM-Budget + " + std::to_string(reserve) +
        " GiB Host-Reserve). Speicher freigeben oder /etc/magbot/config.json prüfen.");
  double load;
  getloadavg(&load, 1);
  if (load >
      c.find("max_host_load_per_cpu")->asNum() * sysconf(_SC_NPROCESSORS_ONLN))
    throw std::runtime_error("Host load too high");
}
static std::string prepare_browser(const std::string &n);
static void provision_git(const std::string &n) {
  auto record = marker(n);
  if (!str(record, "git_user").empty() && num(record, "git_auth_version") == 2)
    return;
  auto username = domain(n);
  if (!str(record,"git_user").empty() && str(record,"git_user") != username)
    throw std::runtime_error("Gitea ownership mismatch");
  // Register ownership before provisioning: retry/teardown can revoke the
  // account.
  record["git_user"] = username;
  write(dir(n) / "metadata.json", mj::dump(record));
  auto end = std::chrono::steady_clock::now() + std::chrono::seconds(90);
  while (state(n) != "ready") {
    if (std::chrono::steady_clock::now() > end)
      throw std::runtime_error("Guest not ready for Git provisioning");
    std::this_thread::sleep_for(std::chrono::milliseconds(500));
  }
  // The account still accepts its old credential until the new token is
  // atomically installed inside the ready guest. No VM/model restart.
  auto issued=run({"/usr/local/sbin/mag-gitea-bot-auth","issue",username},60);
  const auto password=trim(issued.out);
  if(issued.code || !std::regex_match(password,std::regex("[A-Za-z0-9_]{32,128}")))
    throw std::runtime_error("Gitea bot token unavailable");
  std::string credential =
      "http://" + username + ":" + password + "@192.168.122.1:3001\n";
  if(guest_payload(n,credential,"/home/bot/.git-credentials","--write",30).code)
    throw std::runtime_error("Guest Git credential installation failed");
  std::string script =
      "umask 077; chmod 600 /home/bot/.git-credentials; git config --global credential.helper "
      "store; git config --global user.name " +
      quote(username) + "; git config --global user.email " +
      quote(username + "@mag.local") + "; printf %s " +
      quote("Gitea: http://192.168.122.1:3001 . Your account " + username +
            " is a restricted, non-admin user. You have read/write only in "
            "your own org bots-" + username.substr(7) +
            " (create repos there). Other repos are not visible to you. "
            "There is no host deploy runner. Use git clone/push and the "
            "Gitea API with your credential. Never share credentials in "
            "chat.\n") +
      " > /home/bot/GIT_ACCESS.md; printf %s " + quote(BOT_CONTEXT_MD) +
      " > /home/bot/MAG_CONTEXT.md";
  auto result = guest(
      n, {"/usr/sbin/runuser", "-u", "bot", "--", "/bin/bash", "-lc", script},
      30);
  if (result.code)
    throw std::runtime_error("Guest Git configuration failed");
  if(run({"/usr/local/sbin/mag-gitea-bot-auth","commit",username},60).code)
    throw std::runtime_error("Gitea bot account conversion failed");
  record["git_auth_version"]=2;
  write(dir(n) / "metadata.json",mj::dump(record));
}
static void undefine_domain(const std::string &n) {
  if (!exists(n))
    return;
  // Whatever it is doing (running, paused, hanging in a shutdown, crashed):
  // only a domain that is off can be undefined for good.
  auto s = trim(virsh({"domstate", domain(n)}));
  if (s != "shut off")
    run({"/usr/bin/virsh", "-c", "qemu:///system", "destroy", domain(n)});
  auto r = run({"/usr/bin/virsh", "-c", "qemu:///system", "undefine",
                domain(n), "--nvram"});
  if (r.code && exists(n))
    virsh({"undefine", domain(n)});
  if (exists(n))
    throw std::runtime_error("VM remains defined; refusing disk deletion");
}
static fs::path unit_of(const std::string &n) {
  return fs::path("/etc/systemd/system") / (domain(n) + ".service");
}
// A record that was cut off or damaged must not keep a broken VM alive: the
// directory is this VM's by its name, the record goes. One that can be read
// and names another VM is someone else's: refused.
static void settle_record(const std::string &n) {
  const auto p = dir(n) / "metadata.json";
  if (!fs::exists(p)) return;
  const std::string text = read(p);
  Val v;
  try { v = json(text); } catch (const std::exception &) {}
  if (v.isObj()) (void)marker(n);
  else fs::remove(p);
}
// The VM itself: unit, domain and its directory with the disk. Nothing of it
// is kept. A directory with another VM's record is refused (marker).
static void teardown(const std::string &n) {
  auto d = dir(n);
  if (fs::exists(d / "metadata.json")) marker(n);
  // Stop the loaded service before removing its domain/disk. Refuse if that fails.
  const fs::path unit = unit_of(n);
  if (fs::is_regular_file(unit) && !fs::is_symlink(unit))
    checked({"systemctl", "disable", "--now", domain(n) + ".service"});
  undefine_domain(n);
  std::string git_user;
  if (fs::exists(d / "metadata.json")) {
    auto owned = marker(n);
    git_user = str(owned, "git_user");
    if (!git_user.empty() && git_user != domain(n))
      throw std::runtime_error("Gitea ownership mismatch");
  }
  if (!git_user.empty()) {
    // The credential on this disk stops working. The account itself stays for
    // the same bot's next VM (a reset); only a purge deletes it.
    if (!gitea_lock(git_user))
      throw std::runtime_error(
          "Could not revoke bot Git credential; registry retained");
  }
  // Guest trust anchors live only on this overlay. remove_all drops them
  // with the disk; the read-only golden image is never modified.
  fs::remove_all(d);
  std::error_code ec;
  if (fs::is_regular_file(unit) && !fs::is_symlink(unit)) {
    fs::remove(unit, ec);
    if (ec) throw std::runtime_error("Could not remove stopped bot unit");
    checked({"systemctl", "daemon-reload"});
  }
}
static std::string prepare_browser(const std::string &n) {
  // Best-effort. spawn used to tear the new VM down when this guest script
  // returned non-zero ("Browser namespace profile failed"). Profiles are
  // separate files so one attachment cannot sink the other. Each profile is
  // loaded with abi first, then as a minimal profile. Chrome apt is skipped
  // when the binary exists or dl.google.com is unreachable (offline mode
  // drops guest forwarding).
  const std::string script = R"SH(warn() { printf 'WARN: %s\n' "$*"; }
aa_load() {
  file=$1
  name=$2
  bin=$3
  if ! command -v apparmor_parser >/dev/null 2>&1; then
    warn "apparmor_parser missing; skipped $name"
    return 0
  fi
  cat > "$file" <<ENDPROFILE
abi <abi/4.0>,
include <tunables/global>
profile $name "$bin" flags=(unconfined) {
 userns,
}
ENDPROFILE
  if err=$(apparmor_parser -r "$file" 2>&1); then
    echo "loaded $name"
    return 0
  fi
  warn "apparmor $name with abi failed; retrying minimal profile"
  [ -n "$err" ] && printf '%s\n' "$err"
  cat > "$file" <<ENDPROFILE
profile $name $bin flags=(unconfined) {
 userns,
}
ENDPROFILE
  if err=$(apparmor_parser -r "$file" 2>&1); then
    echo "loaded $name (minimal)"
    return 0
  fi
  warn "apparmor $name not loaded"
  [ -n "$err" ] && printf '%s\n' "$err"
  return 0
}
aa_load /etc/apparmor.d/mag-google-chrome mag-google-chrome /opt/google/chrome/chrome
aa_load /etc/apparmor.d/mag-chromium mag-chromium '/opt/magbot/browsers/chromium-*/chrome-linux/chrome'
if [ ! -x /opt/google/chrome/chrome ]; then
  if [ -r /etc/profile.d/mag-audit-proxy.sh ]; then
    . /etc/profile.d/mag-audit-proxy.sh || warn "audit proxy profile failed"
  fi
  if curl -fsS --connect-timeout 8 --max-time 15 -o /dev/null https://dl.google.com/linux/linux_signing_key.pub; then
    install -d -m 0755 /etc/apt/keyrings
    if curl -fsSL --connect-timeout 8 --max-time 20 https://dl.google.com/linux/linux_signing_key.pub | gpg --dearmor --yes -o /etc/apt/keyrings/google-chrome.gpg \
      && printf '%s\n' 'deb [arch=amd64 signed-by=/etc/apt/keyrings/google-chrome.gpg] https://dl.google.com/linux/chrome/deb/ stable main' > /etc/apt/sources.list.d/google-chrome.list \
      && timeout 40 apt-get -o Acquire::Retries=2 -o Acquire::http::Timeout=15 -o Acquire::https::Timeout=15 update -qq -o Dir::Etc::sourcelist=sources.list.d/google-chrome.list -o Dir::Etc::sourceparts=- -o APT::Get::List-Cleanup=0 \
      && DEBIAN_FRONTEND=noninteractive timeout 70 apt-get install -y -qq google-chrome-stable fonts-liberation; then
      echo "installed google-chrome-stable"
    else
      warn "google-chrome apt failed; keeping the image browser"
    fi
  else
    warn "dl.google.com unreachable; skipped Chrome apt"
  fi
fi
locale -a | grep -qi de_DE.utf8 || { locale-gen de_DE.UTF-8 >/dev/null 2>&1 || true; }
exit 0
)SH";
  auto result = guest(n, {"/bin/bash", "-lc", script}, 160);
  if (result.code) {
    std::string tail = result.out;
    if (tail.size() > 800)
      tail = tail.substr(tail.size() - 800);
    throw std::runtime_error("Browser namespace profile failed: " + tail);
  }
  return result.out;
}
// Central web audit (ops/audit): every guest reaches the web only through the
// logging proxy on the VM gateway and trusts its CA. Inputs are installed by
// ops/audit/install-audit.sh into /etc/mag-audit/vm/; without them (audit not
// installed) the guest stays unchanged. Idempotent: a checksum of CA, script
// and proxy URL is stored in the guest and identical runs return early.
static std::string base64(const std::string &in) {
  static const char *abc =
      "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
  std::string out;
  size_t i = 0;
  for (; i + 2 < in.size(); i += 3) {
    unsigned v = ((unsigned char)in[i] << 16) |
                 ((unsigned char)in[i + 1] << 8) | (unsigned char)in[i + 2];
    out += abc[(v >> 18) & 63];
    out += abc[(v >> 12) & 63];
    out += abc[(v >> 6) & 63];
    out += abc[v & 63];
  }
  if (i < in.size()) {
    unsigned v = (unsigned char)in[i] << 16;
    if (i + 1 < in.size())
      v |= (unsigned char)in[i + 1] << 8;
    out += abc[(v >> 18) & 63];
    out += abc[(v >> 12) & 63];
    out += i + 1 < in.size() ? abc[(v >> 6) & 63] : '=';
    out += '=';
  }
  return out;
}
static std::string audit_proxy(const std::string &n) {
  const fs::path vmdir = env("MAG_AUDIT_VM_DIR", "/etc/mag-audit/vm");
  if (!fs::exists(vmdir / "mag-audit-ca.crt") ||
      !fs::exists(vmdir / "vm-proxy-setup.sh") ||
      !fs::exists(vmdir / "proxy.env"))
    return "skipped (central audit not installed)";
  std::string proxy;
  std::istringstream pe(read(vmdir / "proxy.env"));
  for (std::string line; std::getline(pe, line);)
    if (line.rfind("MAG_PROXY=", 0) == 0)
      proxy = trim(line.substr(10));
  if (!std::regex_match(proxy, std::regex("http://[0-9.]+:[0-9]{2,5}")))
    throw std::runtime_error("Invalid audit proxy in proxy.env");
  const std::string wrapper = R"SH(set -e
sum=$(printf '%s\n%s\n%s\n%s' "$1" "$2" "$3" "$4" | sha256sum | cut -d' ' -f1)
if [ "$(cat /var/lib/magbot/audit-proxy.sum 2>/dev/null)" = "$sum" ]; then
  echo "audit proxy unchanged"; exit 0
fi
t=$(mktemp -d)
printf %s "$1" | base64 -d > "$t/ca.crt"
printf %s "$2" | base64 -d > "$t/setup.sh"
printf %s "$4" | base64 -d > "$t/roots.pem"
bash "$t/setup.sh" "$3" "$t/ca.crt" "$t/roots.pem"
rm -rf "$t"
install -d -m 0755 /var/lib/magbot
printf %s "$sum" > /var/lib/magbot/audit-proxy.sum
)SH";
  // Public ISRG roots (Let's Encrypt Generation Y). Absent on a host that has
  // not deployed ops/trust yet: the guest keeps its image trust store.
  std::string roots;
  if (fs::is_regular_file(vmdir / "isrg-roots.pem"))
    roots = read(vmdir / "isrg-roots.pem");
  auto r = guest(n,
                 {"/bin/bash", "-c", wrapper, "mag-audit-proxy",
                  base64(read(vmdir / "mag-audit-ca.crt")),
                  base64(read(vmdir / "vm-proxy-setup.sh")), proxy,
                  base64(roots)},
                 600);
  if (r.code)
    throw std::runtime_error("Audit proxy setup failed: " +
                             r.out.substr(r.out.size() > 800
                                              ? r.out.size() - 800
                                              : 0));
  return trim(r.out);
}
// No VM reaches another one. The host's firewall keeps them from each other
// on the way through the host; on the bridge itself isolated ports do: such a
// port talks to the gateway only. New VMs are made that way (spawn); this puts
// it on one from before, in its definition and on the running port.
static void isolate(const std::string &n) {
  marker(n);
  std::string xml = virsh({"dumpxml", domain(n), "--inactive"});
  bool changed = false;
  for (size_t at = 0; (at = xml.find("<interface ", at)) != std::string::npos;) {
    const size_t end = xml.find("</interface>", at);
    if (end == std::string::npos) throw std::runtime_error("Unreadable VM definition");
    if (xml.substr(at, end - at).find("<port isolated=") == std::string::npos) {
      xml.insert(end, "<port isolated='yes'/>");
      changed = true;
    }
    at = xml.find("</interface>", at) + 1;
  }
  if (changed) {
    const auto file = dir(n) / "domain.xml";
    write(file, xml);
    virsh({"define", file.string()});
    fs::remove(file);
  }
  if (trim(virsh({"domstate", domain(n)})) == "running") {
    std::istringstream rows(virsh({"domiflist", domain(n)}));
    for (std::string line; std::getline(rows, line);) {
      std::istringstream in(line);
      std::string port;
      if (in >> port && std::regex_match(port, std::regex("vnet[0-9]+")))
        checked({"/usr/sbin/bridge", "link", "set", "dev", port, "isolated", "on"}, 10);
    }
  }
  std::cout << n << (changed ? ": isolated now\n" : ": isolated\n");
}
// Checks only. Creates nothing: no domain, directory, unit or room entry.
static void preflight(const Val &c) {
  if (!fs::exists("/dev/kvm"))
    throw std::runtime_error("preflight failed: kvm");
  auto golden = root / "base/golden.qcow2";
  if (fs::is_symlink(root) || fs::is_symlink(root / "bots") ||
      fs::is_symlink(golden))
    throw std::runtime_error("preflight failed: datadir");
  if (!fs::is_regular_file(golden) || fs::file_size(golden) < 100 * 1024 * 1024)
    throw std::runtime_error("preflight failed: golden");
  if ((fs::status(golden).permissions() & fs::perms::owner_write) !=
      fs::perms::none)
    throw std::runtime_error("preflight failed: golden");
  for (const char *tool : {"/usr/bin/qemu-img", "/usr/bin/virt-install",
                           "/usr/bin/cloud-localds", "/usr/bin/virsh"})
    if (!fs::is_regular_file(tool))
      throw std::runtime_error(std::string("preflight failed: unit"));
  auto network = str(c, "network");
  if (!std::regex_match(network, std::regex("[A-Za-z0-9._-]{1,64}")))
    throw std::runtime_error("preflight failed: network");
  try {
    virsh({"net-info", network});
  } catch (const std::exception &) {
    throw std::runtime_error("preflight failed: network");
  }
  try {
    virsh({"version"});
  } catch (const std::exception &) {
    throw std::runtime_error("preflight failed: unit");
  }
}
// Keep bot vCPUs and the qemu emulator thread off the model cores (live
// 17:50: unpinned vCPUs on cores 0, 9, 27 stalled the 14 lockstep llama
// threads, decode 6-8 instead of 17-18 tok/s).
static void pin(const std::string &n, int vcpus, bool running) {
  const std::string cpus = vm_cpus();
  auto set = [&](std::vector<std::string> command) {
    if (running) command.push_back("--live");
    command.push_back("--config");
    virsh(command);
  };
  for (int v = 0; v < vcpus; ++v) set({"vcpupin", domain(n), std::to_string(v), cpus});
  set({"emulatorpin", domain(n), cpus});
}
static void spawn(const std::string &n, int cpu, int ram, int disk,
                  const Val &c) {
  auto d = dir(n);
  if (fs::exists(d) || exists(n))
    throw std::runtime_error("Bot already exists");
  auto rows = registry();
  admission(c, rows, cpu, ram, disk);
  auto golden = root / "base/golden.qcow2";
  if (!fs::is_regular_file(golden) || fs::is_symlink(golden) ||
      fs::file_size(golden) < 100 * 1024 * 1024)
    throw std::runtime_error("Warm golden image required");
  if ((fs::status(golden).permissions() & fs::perms::owner_write) !=
      fs::perms::none)
    throw std::runtime_error("Golden image must be read-only");
  auto network = str(c, "network");
  auto info = virsh({"net-info", network});
  if (!std::regex_search(info, std::regex("Active:\\s+yes")))
    virsh({"net-start", network});
  virsh({"net-autostart", network});
  fs::create_directories(d);
  chmod(d.c_str(), 0711);
  Val r = Val::object();
  r["id"] = n;
  r["domain"] = domain(n);
  r["vcpus"] = cpu;
  r["ram_gib"] = ram;
  r["disk_gib"] = disk;
  r["created_at"] = (long)time(nullptr);
  r["state"] = "provisioning";
  write(d / "metadata.json", mj::dump(r));
  try {
    checked({"qemu-img", "create", "-f", "qcow2", "-F", "qcow2", "-b",
             golden.string(), (d / "root.qcow2").string(),
             std::to_string(disk) + "G"});
    auto g = getgrnam("kvm");
    if (!g || chown((d / "root.qcow2").c_str(), 0, g->gr_gid) ||
        chmod((d / "root.qcow2").c_str(), 0660))
      throw std::runtime_error("Disk permissions failed");
    // Golden contains the browser and guest agent; cloud-init only refreshes
    // identity.
    write(d / "user-data",
          "#cloud-config\nhostname: " + domain(n) +
              "\nssh_deletekeys: true\nssh_genkeytypes: [rsa, ecdsa, "
              "ed25519]\nusers:\n  - name: bot\n    shell: /bin/bash\n    "
              "lock_passwd: true\n    sudo: false\nruncmd:\n  - [systemctl, "
              "enable, --now, qemu-guest-agent]\n  - [sh, -c, 'mkdir -p "
              "/var/lib/magbot && touch /var/lib/magbot/ready']\n");
    write(d / "meta-data", "instance-id: " + domain(n) + "-" + randomhex() +
                               "\nlocal-hostname: " + domain(n) + "\n");
    write(d / "network-config",
          "version: 2\nethernets:\n  default:\n    match:\n      name: ens*\n  "
          "  dhcp4: true\n    dhcp6: false\n    dhcp-identifier: mac\n");
    checked({"cloud-localds", "--network-config",
             (d / "network-config").string(), (d / "seed.iso").string(),
             (d / "user-data").string(), (d / "meta-data").string()});
    chmod((d / "seed.iso").c_str(), 0644);
    checked({"virt-install",
             "--connect",
             "qemu:///system",
             "--virt-type",
             "kvm",
             "--name",
             domain(n),
             "--memory",
             std::to_string(ram * 1024),
             "--vcpus",
             std::to_string(cpu),
             "--cpu",
             "host-passthrough",
             "--import",
             "--noautoconsole",
             "--osinfo",
             "detect=off,require=off",
             "--graphics",
             "none",
             "--network",
             // An isolated port of the bridge (see isolate).
             "network=" + network + ",model=virtio,xpath0.set=./port/@isolated,xpath0.value=yes",
             "--disk",
             "path=" + (d / "root.qcow2").string() + ",format=qcow2,bus=virtio",
             "--disk",
             "path=" + (d / "seed.iso").string() + ",device=cdrom,readonly=on",
             "--channel",
             "unix,target.type=virtio,target.name=org.qemu.guest_agent.0",
             "--boot",
             "hd",
             "--check",
             "all=on"},
            180);
    virsh({"schedinfo", domain(n), "--set", "vcpu_period=100000", "--set",
           "vcpu_quota=" + std::to_string(cpu * 100000), "--live", "--config"});
    pin(n, cpu, true);
    virsh({"blkdeviotune", domain(n), "vda", "--total-bytes-sec",
           std::to_string(num(c, "disk_bytes_sec")), "--total-iops-sec",
           std::to_string(num(c, "disk_iops_sec")), "--live", "--config"});
    virsh({"autostart", domain(n)});
    r["state"] = "booting";
    write(d / "metadata.json", mj::dump(r));
    provision_git(n);
    try {
      auto browser = prepare_browser(n);
      if (browser.find("WARN:") != std::string::npos)
        std::cerr << browser;
    } catch (const std::exception &e) {
      // The bot stays usable. Retry with: sudo magbot browser-sandbox <id>
      std::cerr << "WARNING: " << e.what() << '\n';
    }
    try {
      std::cerr << "audit-proxy: " << audit_proxy(n) << '\n';
    } catch (const std::exception &e) {
      // The bot stays usable; its web access is blocked until the proxy
      // setup succeeds (sudo magbot audit-proxy <id>).
      std::cerr << "WARNING: " << e.what() << '\n';
    }
  } catch (...) {
    teardown(n);
    throw;
  }
  std::cout << "Created " << domain(n) << " from golden image\n";
}
// Saves of a bot's VM: its overlay on the golden image (everything the bot
// ever did in it: files, programs, browser data, its site) at one moment,
// compressed, in saves/<id>/<stamp>-<kind>/. A running VM keeps running: an
// external snapshot (frozen through the guest agent where it answers) makes
// the overlay read-only for the copy, and a shallow block commit takes what
// was written meanwhile back into it. A restore puts a save in place of the
// overlay; the overlay it replaces is kept as a save of its own first, so a
// restore can be undone. A reset leaves the saves alone.
static fs::path saves_root = root / "saves";
static fs::path saves_of(const std::string &n) { return saves_root / valid(n); }
static fs::path golden_path() { return root / "base/golden.qcow2"; }
static fs::path side_overlay(const std::string &n) { return dir(n) / "root.save-overlay.qcow2"; }
static fs::path room_state() { return env("MAG_ROOM_STATE", "/var/lib/magbot/room"); }
// Whose is this VM? The room's bots.json decides, read under the lifecycle
// lock. A VM a bot is bound to or being reset with is purged only while that
// bot is being removed; a registry that cannot be read refuses everything.
static void may_purge(const std::string &n) {
  const auto bots = json(read(room_state() / "bots.json"));
  if (!bots.isArr() || bots.asArr().empty()) throw std::runtime_error("Invalid room registry; nothing removed");
  for (const auto &bot : bots.asArr()) {
    if (!bot.isObj() || str(bot, "id").empty()) throw std::runtime_error("Invalid bot record; nothing removed");
    const Val *reset = bot.find("reset");
    if ((str(bot, "vm") == n || (reset && str(*reset, "vm") == n)) && !bot.find("removing"))
      throw std::runtime_error("VM " + n + " belongs to bot " + str(bot, "id") + "; nothing removed");
  }
}
// Everything the host has under this VM's name, for good: the VM, its Git
// account with its repositories, its saves and the key of its live picture.
// (Its site is ops/bots/site.sh, called by magbot-agent-ctl.) Each step can be
// done again; nothing there is success.
static void purge(const std::string &n) {
  may_purge(n);
  settle_record(n);
  teardown(n);
  if (!gitea_delete(domain(n))) throw std::runtime_error("Git account of " + n + " could not be deleted");
  fs::remove_all(saves_of(n));
  fs::remove(room_state() / "browser-udp-keys" / (n + ".key"));
  std::cout << "Removed " << domain(n) << " and everything it had\n";
}
// One save or restore of one bot at a time; reset and purge wait for it.
static int bot_lock(const std::string &n) {
  int fd = open(("/run/lock/magbot-" + valid(n) + ".lock").c_str(), O_CREAT | O_WRONLY | O_CLOEXEC, 0600);
  if (fd < 0 || flock(fd, LOCK_EX)) throw std::runtime_error("Bot lock failed");
  return fd;
}
static std::string disk_source(const std::string &n, bool persistent = false) {
  std::istringstream lines(virsh(persistent ? std::vector<std::string>{"domblklist", domain(n), "--inactive"}
                                            : std::vector<std::string>{"domblklist", domain(n)}));
  for (std::string line; std::getline(lines, line);) {
    std::istringstream in(line);
    std::string target, source;
    if (in >> target >> source && target == "vda") return source;
  }
  return "";
}
// A save that was cut off between snapshot and commit left the VM writing
// into the side overlay: it goes back into the bot's own disk first.
static void settle_disk(const std::string &n) {
  if (!exists(n)) return;
  const auto own = (dir(n) / "root.qcow2").string();
  if (disk_source(n) != own) {
    if (trim(virsh({"domstate", domain(n)})) != "running") virsh({"start", domain(n)}, 60);
    // --shallow: only into the disk right below; never into the golden image.
    virsh({"blockcommit", domain(n), "vda", "--active", "--shallow", "--pivot", "--wait"}, 3600);
    if (disk_source(n) != own) throw std::runtime_error("VM disk did not return to its overlay");
  }
  // The definition it boots from names its own disk again too.
  if (disk_source(n, true) != own) {
    std::string xml = virsh({"dumpxml", domain(n), "--inactive"});
    const auto side = side_overlay(n).string();
    for (size_t at; (at = xml.find(side)) != std::string::npos;) xml.replace(at, side.size(), own);
    const auto file = dir(n) / "domain.xml";
    write(file, xml);
    virsh({"define", file.string()});
    fs::remove(file);
  }
  std::error_code ec;
  fs::remove(side_overlay(n), ec);
}
static void need_space(const fs::path &for_file) {
  struct statvfs s{};
  if (statvfs(root.c_str(), &s)) throw std::runtime_error("Free space unknown");
  const double free_gib = (double)s.f_bavail * s.f_frsize / (1024.0 * 1024 * 1024);
  const double need_gib = (fs::exists(for_file) ? fs::file_size(for_file) / (1024.0 * 1024 * 1024) : 0) + 30;
  if (free_gib < need_gib)
    throw std::runtime_error("Not enough disk space for a save (" + std::to_string((int)free_gib) + " GiB free)");
}
static std::string stamp_now() {
  char stamp[32];
  const std::time_t now = std::time(nullptr);
  std::strftime(stamp, sizeof stamp, "%Y%m%dT%H%M%SZ", std::gmtime(&now));
  return stamp;
}
static void write_meta(const fs::path &d, const std::string &n, const std::string &kind) {
  Val m = Val::object();
  m["bot"] = n;
  m["kind"] = kind;
  m["created_at"] = (long)time(nullptr);
  m["bytes"] = (double)fs::file_size(d / "root.qcow2");
  m["golden_bytes"] = (double)fs::file_size(golden_path());
  write(d / "META.json", mj::dump(m));
}
// The overlay (backed by the golden image) as a compressed copy; only what
// the bot changed is in it.
static void copy_overlay(const fs::path &from, const fs::path &to, bool compress) {
  std::vector<std::string> cmd{"/usr/bin/taskset", "-c", vm_cpus(), "/usr/bin/nice", "-n", "10",
                               "/usr/bin/qemu-img", "convert", "-U", "-O", "qcow2"};
  if (compress) cmd.push_back("-c");
  cmd.insert(cmd.end(), {"-B", golden_path().string(), "-F", "qcow2", from.string(), to.string()});
  checked(cmd, 7200);
}
static void keep_newest(const std::string &n) {
  std::vector<fs::path> all;
  if (!fs::exists(saves_of(n))) return;
  for (auto &e : fs::directory_iterator(saves_of(n)))
    if (e.is_directory() && !fs::is_symlink(e) && e.path().filename().string()[0] != '.' && fs::exists(e.path() / "META.json"))
      all.push_back(e.path());
  std::sort(all.begin(), all.end());
  for (size_t i = 0; i + 1 < all.size(); ++i) {
    std::cout << "Removed old save " << all[i].filename().string() << '\n';
    fs::remove_all(all[i]);
  }
}
static std::string save(const std::string &n, const std::string &kind) {
  marker(n);
  const auto own = dir(n) / "root.qcow2";
  if (!fs::is_regular_file(own)) throw std::runtime_error("VM has no disk");
  settle_disk(n);
  need_space(own);
  fs::create_directories(saves_of(n));
  chmod(saves_root.c_str(), 0700);
  // Parts of a save that was cut off.
  for (auto &e : fs::directory_iterator(saves_of(n)))
    if (e.path().filename().string()[0] == '.') fs::remove_all(e.path());
  const std::string id = stamp_now() + "-" + kind;
  const auto part = saves_of(n) / ("." + id);
  fs::create_directories(part);
  const bool running = exists(n) && trim(virsh({"domstate", domain(n)})) == "running";
  if (!running) {
    copy_overlay(own, part / "root.qcow2", true);
  } else {
    std::vector<std::string> snap{"snapshot-create-as", "--domain", domain(n), "--name", "mag-save-" + id,
                                  "--disk-only", "--atomic", "--no-metadata",
                                  "--diskspec", "vda,snapshot=external,file=" + side_overlay(n).string(),
                                  "--diskspec", "hda,snapshot=no"};
    std::vector<std::string> quiet{"/usr/bin/virsh", "-c", "qemu:///system"};
    quiet.insert(quiet.end(), snap.begin(), snap.end());
    quiet.push_back("--quiesce");
    // Frozen file systems where the guest agent answers, else as after a power
    // cut. One that failed late may have switched the disk all the same: the
    // side overlay then holds what the VM writes and is not touched.
    if (run(quiet, 120).code && disk_source(n) == own.string()) {
      std::error_code ec;
      fs::remove(side_overlay(n), ec);
      virsh(snap, 120);
    }
    try {
      copy_overlay(own, part / "root.qcow2", true);
    } catch (...) {
      settle_disk(n);
      throw;
    }
    settle_disk(n);
  }
  write_meta(part, n, kind);
  fs::rename(part, saves_of(n) / id);
  keep_newest(n);
  return id;
}
static Val saves_list(const std::string &n) {
  Val out = Val::array();
  if (!fs::exists(saves_of(n))) return out;
  std::vector<fs::path> all;
  for (auto &e : fs::directory_iterator(saves_of(n)))
    if (e.is_directory() && e.path().filename().string()[0] != '.' && fs::exists(e.path() / "META.json"))
      all.push_back(e.path());
  std::sort(all.rbegin(), all.rend());
  for (auto &p : all) {
    try {
      Val m = json(read(p / "META.json"));
      m["id"] = p.filename().string();
      out.push(m);
    } catch (...) {
    }
  }
  return out;
}
static void shut_off(const std::string &n) {
  if (!exists(n) || trim(virsh({"domstate", domain(n)})) == "shut off") return;
  run({"/usr/bin/virsh", "-c", "qemu:///system", "shutdown", domain(n)}, 20);
  for (int i = 0; i < 60 && trim(virsh({"domstate", domain(n)})) != "shut off"; ++i) sleep(1);
  if (trim(virsh({"domstate", domain(n)})) != "shut off") virsh({"destroy", domain(n)});
}
// The disk a restore replaced becomes a save of its own (a rename, no copy).
static void keep_replaced(const std::string &n) {
  const auto old = dir(n) / "root.qcow2.before";
  if (!fs::is_regular_file(old)) return;
  fs::create_directories(saves_of(n));
  const auto to = saves_of(n) / (stamp_now() + "-vor-wiederherstellung");
  const auto part = saves_of(n) / ("." + to.filename().string());
  fs::create_directories(part);
  fs::rename(old, part / "root.qcow2");
  write_meta(part, n, "vor-wiederherstellung");
  fs::rename(part, to);
}
// Puts save <id> in place of the bot's disk. The new disk is made and checked
// while the VM still runs on its old one; only then it is switched off, and
// it goes back to the old disk when it does not start with the new one.
// <token> names this restore: one that already went through with it is not
// done again (the room repeats an order that a restart cut off).
static void restore(const std::string &n, const std::string &id, const std::string &token) {
  marker(n);
  if (!std::regex_match(id, std::regex("[0-9]{8}T[0-9]{6}Z-[a-z-]{1,24}")) ||
      !std::regex_match(token, std::regex("[a-f0-9]{8,64}")))
    throw std::runtime_error("Invalid save");
  const auto done = dir(n) / "RESTORED", swapping = dir(n) / "RESTORING";
  const auto own = dir(n) / "root.qcow2", old = dir(n) / "root.qcow2.before", fresh = dir(n) / "root.qcow2.new";
  const auto word = [](const fs::path &p) { return fs::exists(p) ? trim(read(p)) : std::string(); };
  if (fs::exists(old)) {
    // An earlier restore was cut off: it had gone through and only its last
    // step is missing, or the old disk goes back to its place.
    if (!word(swapping).empty() && word(swapping) == word(done)) {
      keep_replaced(n);
    } else {
      shut_off(n);
      fs::rename(old, own);
      virsh({"start", domain(n)}, 60);
    }
  }
  if (word(done) == token) {
    std::cout << "Restore " << token << " already done\n";
    return;
  }
  const auto from = saves_of(n) / id / "root.qcow2";
  if (!fs::is_regular_file(from) || fs::is_symlink(from)) throw std::runtime_error("No such save");
  need_space(from);
  settle_disk(n);
  std::error_code ec;
  fs::remove(fresh, ec);
  copy_overlay(from, fresh, false);
  auto g = getgrnam("kvm");
  if (!g || chown(fresh.c_str(), 0, g->gr_gid) || chmod(fresh.c_str(), 0660))
    throw std::runtime_error("Disk permissions failed");
  checked({"/usr/bin/qemu-img", "check", "-q", fresh.string()}, 1800);
  shut_off(n);
  write(swapping, token);
  if (fs::is_regular_file(own)) fs::rename(own, old);
  try {
    fs::rename(fresh, own);
    virsh({"start", domain(n)}, 60);
  } catch (...) {
    if (fs::is_regular_file(old)) {
      shut_off(n);
      fs::rename(old, own);
      virsh({"start", domain(n)}, 60);
    }
    throw;
  }
  write(done, token);
  keep_replaced(n);
  // Its Git credential, browser sandbox and proxy are those of today.
  try {
    provision_git(n);
  } catch (const std::exception &e) {
    std::cerr << "WARNING: " << e.what() << '\n';
  }
  try {
    auto browser = prepare_browser(n);
    if (browser.find("WARN:") != std::string::npos) std::cerr << browser;
  } catch (const std::exception &e) {
    std::cerr << "WARNING: " << e.what() << '\n';
  }
  try {
    std::cerr << "audit-proxy: " << audit_proxy(n) << '\n';
  } catch (const std::exception &e) {
    std::cerr << "WARNING: " << e.what() << '\n';
  }
  keep_newest(n);
  std::cout << "Restored " << domain(n) << " to " << id << '\n';
}
int main(int argc, char **argv) {
  try {
    setenv("LC_ALL", "C", 1);
    if (geteuid() != 0)
      throw std::runtime_error("Run with sudo");
    if (argc < 2)
      throw std::runtime_error(
          "Usage: magbot status|inspect|exec|spawn|purge|reset|isolate|doctor|preflight|audit-proxy|"
          "save|saves|restore [ID]; magbot save-all KIND; magbot pin-all");
    auto c = cfg();
    std::string action = argv[1], n = argc > 2 ? argv[2] : "";
    if (action == "preflight") {
      if (argc != 2)
        throw std::runtime_error("Usage: magbot preflight");
      preflight(c);
      std::cout << "preflight ok\n";
      return 0;
    }
    if (!n.empty())
      valid(n);
    fs::create_directories(root / "bots");
    chmod(root.c_str(), 0711);
    chmod((root / "bots").c_str(), 0711);
    if (action == "status") {
      for (auto &r : registry()) {
        auto id = str(r, "id");
        if (!n.empty() && id != n)
          continue;
        std::cout << std::left << std::setw(33) << id << std::setw(12)
                  << state(id) << num(r, "vcpus") << " vCPU  "
                  << num(r, "ram_gib") << " GiB RAM  " << num(r, "disk_gib")
                  << " GiB disk\n";
      }
      return 0;
    }
    if (action == "doctor") {
      if (!fs::exists("/dev/kvm"))
        throw std::runtime_error("KVM missing");
      std::cout << "KVM present, " << registry().size() << " registered bots\n";
      return 0;
    }
    if (action == "save-all") {
      // The daily save of every bot (mag-bot-saves.timer); one that fails
      // does not keep the others from theirs.
      const std::string kind = argc > 2 ? argv[2] : "daily";
      if (!std::regex_match(kind, std::regex("[a-z]{1,16}"))) throw std::runtime_error("Invalid save kind");
      int failed = 0;
      for (auto &r : registry()) {
        const auto id = str(r, "id");
        try {
          int bl = bot_lock(id);
          std::cout << id << ": saved " << save(id, kind) << '\n';
          close(bl);
        } catch (const std::exception &e) {
          std::cerr << id << ": " << e.what() << '\n';
          ++failed;
        }
      }
      return failed ? 1 : 0;
    }
    if (action == "pin-all") {
      // After a change of the processor: a VM keeps the CPUs it was made with
      // in its definition, and those may be the model's on the new host.
      for (auto &r : registry()) {
        const auto id = str(r, "id");
        int bl = bot_lock(id);
        pin(id, (int)num(r, "vcpus"), state(id) != "stopped");
        close(bl);
        std::cout << id << ": CPUs " << vm_cpus() << '\n';
      }
      return 0;
    }
    if (n.empty())
      throw std::runtime_error("Bot ID required");
    if (action == "saves") {
      marker(n);
      std::cout << mj::dump(saves_list(n)) << '\n';
      return 0;
    }
    if (action == "save") {
      const std::string kind = argc > 3 ? argv[3] : "manual";
      if (!std::regex_match(kind, std::regex("[a-z]{1,16}"))) throw std::runtime_error("Invalid save kind");
      int bl = bot_lock(n);
      std::cout << "Saved " << save(n, kind) << '\n';
      close(bl);
      return 0;
    }
    if (action == "restore") {
      if (argc != 5) throw std::runtime_error("Usage: magbot restore ID SAVE TOKEN");
      int bl = bot_lock(n);
      restore(n, argv[3], argv[4]);
      close(bl);
      return 0;
    }
    if (action == "file-write") {
      marker(n);
      if (state(n) != "ready") throw std::runtime_error("Guest not ready");
      if (argc != 5 || (std::string(argv[4]) != "--write" &&
                        std::string(argv[4]) != "--append"))
        throw std::runtime_error("Usage: magbot file-write ID PATH --write|--append");
      std::string path = argv[3];
      if (path.empty() || path.size() > 4096)
        throw std::runtime_error("Invalid guest file path");
      auto r = guest_payload(n, from_stdin(), path, argv[4], 180);
      std::cout << r.out;
      return r.code;
    }
    if (action == "exec" && argc >= 4 && std::string(argv[3]) == "--stdin") {
      marker(n);
      if (state(n) != "ready") throw std::runtime_error("Guest not ready");
      const bool live = argc == 6 && std::string(argv[5]) == "--live";
      if (argc > 5 && !live) throw std::runtime_error("Invalid guest timeout arguments");
      int deadline = argc >= 5 ? std::stoi(argv[4]) : 600;
      if (deadline < 1 || deadline > 3600)
        throw std::runtime_error("Guest timeout must be 1..3600 seconds");
      if (live) return guest_live(n, from_stdin(), deadline);
      auto r = guest_payload(n, from_stdin(), "", "", deadline);
      std::cout << r.out;
      return r.code;
    }
    if (action == "exec") {
      marker(n);
      if (state(n) != "ready")
        throw std::runtime_error("Guest not ready");
      std::string script = "cd /home/bot && export "
                           "PLAYWRIGHT_BROWSERS_PATH=/opt/magbot/browsers && ";
      int begin = 3;
      if (argc > 3 && std::string(argv[3]) == "--")
        ++begin;
      if (begin == argc)
        throw std::runtime_error("Guest command required");
      for (int i = begin; i < argc; ++i)
        script += quote(argv[i]) + " ";
      auto r = guest(n, {"/usr/sbin/runuser", "-u", "bot", "--", "/bin/bash",
                         "-lc", script});
      std::cout << r.out;
      return r.code;
    }
    if (action == "browser-sandbox") {
      marker(n);
      std::cout << prepare_browser(n);
      return 0;
    }
    if (action == "audit-proxy") {
      marker(n);
      if (state(n) != "ready")
        throw std::runtime_error("Guest not ready");
      std::cout << audit_proxy(n) << '\n';
      return 0;
    }
    if (action == "git-auth-sync") {
      marker(n);provision_git(n);return 0;
    }
    if (action == "git-sync") {
      marker(n);
      provision_git(n);
      try {
        auto browser = prepare_browser(n);
        if (browser.find("WARN:") != std::string::npos)
          std::cerr << browser;
      } catch (const std::exception &e) {
        std::cerr << "WARNING: " << e.what() << '\n';
      }
      return 0;
    }
    if (action == "verify") {
      // Read-only ownership check for stale persisted room references.
      // Exit 3 ONLY when nothing of the VM is there: no record, no directory,
      // no domain and no unit. Then its name is free. Anything in between, a
      // damaged record and errors of libvirt are errors: they must not
      // trigger automatic recovery or deletion.
      const auto p = dir(n) / "metadata.json";
      if (!fs::exists(p)) {
        if (fs::exists(dir(n)) || fs::exists(unit_of(n)) || exists(n))
          throw std::runtime_error("VM " + n + " is there without its record");
        std::cerr << "MAG_VM_METADATA_MISSING " << n << '\n';
        return 3;
      }
      if (!fs::is_regular_file(p))
        throw std::runtime_error("VM metadata is not a regular file");
      (void)marker(n);
      std::cout << "MAG_VM_METADATA_OK " << n << '\n';
      return 0;
    }
    if (action == "inspect") {
      auto r = marker(n);
      r["vm_defined"] = exists(n);
      r["vm_state"] = state(n);
      std::cout << mj::dump(r) << '\n';
      return 0;
    }
    int lock =
        open(env("MAGBOT_LOCK", "/run/lock/magbot.lock").c_str(), O_CREAT | O_WRONLY | O_CLOEXEC, 0600);
    if (lock < 0 || flock(lock, LOCK_EX))
      throw std::runtime_error("Lifecycle lock failed");
    // A save or restore of this bot that is under way ends first.
    const int own_lock = bot_lock(n);
    if (action == "purge") {
      purge(n);
    } else if (action == "isolate") {
      isolate(n);
    } else if (action == "reset") {
      // The owner's reset of one bot: its VM as it was on its first day. The
      // overlay (everything the bot ever did in it) is deleted, not kept, and
      // a new one is made on the golden image, under the same name and with
      // the same size. It does not matter what is left of the old VM: a
      // running, stopped or hanging domain, a directory without a disk, a
      // spawn that was cut off half way, or nothing at all. So a reset that
      // was interrupted is simply run again.
      int cpu = num(c, "default_vcpus"), ram = num(c, "default_ram_gib"),
          disk = num(c, "default_disk_gib");
      settle_record(n); // without a readable record the VM gets the default size
      if (fs::exists(dir(n) / "metadata.json")) {
        const auto owned = marker(n);
        if (num(owned, "vcpus") > 0 && num(owned, "ram_gib") > 0 && num(owned, "disk_gib") > 0) {
          cpu = num(owned, "vcpus");
          ram = num(owned, "ram_gib");
          disk = num(owned, "disk_gib");
        }
      }
      // Would the host take the new VM? Asked before the old one goes, so a
      // refusal leaves the bot what it has. (The memory its running VM holds
      // comes back with the teardown; spawn asks about memory itself.)
      {
        auto others = registry();
        others.erase(std::remove_if(others.begin(), others.end(), [&](const Val &r) { return str(r, "id") == n; }), others.end());
        admission(c, others, cpu, ram, disk, !exists(n));
      }
      teardown(n);
      spawn(n, cpu, ram, disk, c);
      std::cout << "Reset " << domain(n) << ": fresh overlay on the golden image\n";
    } else if (action == "spawn") {
      int cpu = num(c, "default_vcpus"), ram = num(c, "default_ram_gib"),
          disk = num(c, "default_disk_gib");
      for (int i = 3; i + 1 < argc; i += 2) {
        std::string arg = argv[i];
        int v = std::stoi(argv[i + 1]);
        if (arg == "--vcpus")
          cpu = v;
        else if (arg == "--ram")
          ram = v;
        else if (arg == "--disk")
          disk = v;
        else
          throw std::runtime_error("Unknown option");
      }
      spawn(n, cpu, ram, disk, c);
    } else
      throw std::runtime_error("Unknown lifecycle action");
    close(own_lock);
    close(lock);
    return 0;
  } catch (const std::exception &e) {
    std::cerr << "ERROR: " << e.what() << '\n';
    return 1;
  }
}

