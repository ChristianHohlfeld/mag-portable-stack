// mag-modeld: the single owner of the model lifecycle.
//
// For each bot in models.json:
//   GGUF missing/partial  -> "downloading"; resumes with mag-model-fetch@<bot>
//                            when no other process is writing the file
//   size == Hugging Face  -> one SHA256 pass, then a <bot>.<kind>.ok stamp
//   verified              -> start mag-model@<bot>.service and watch /health
// Locally provisioned GGUFs use a header check rather than remote metadata.
// The result is /run/mag-models/status.json, which the room shows as
// "lädt herunter", "wird geprüft", "lädt", "bereit". Control verbs arrive as
// files in <state>/control/ (start, stop, restart, freeze, thaw).
// A model file is never deleted, truncated or rewritten here.
#include "json.hpp"

#include <arpa/inet.h>
#include <curl/curl.h>
#include <dirent.h>
#include <fcntl.h>
#include <netinet/in.h>
#include <openssl/evp.h>
#include <signal.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <unistd.h>

#include <algorithm>
#include <atomic>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <deque>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <map>
#include <memory>
#include <regex>
#include <sstream>
#include <string>
#include <thread>
#include <vector>

using mj::Val;
using Clock = std::chrono::steady_clock;

static std::atomic<bool> g_stop{false};
// Overridable for the test fixture (fake systemctl); production uses PATH.
static std::string g_systemctl = "systemctl";
// A download counts as abandoned after this long without growth.
static int g_quiet_s = 75;
static bool g_auto_download = true;
static std::string g_state_dir = "/var/lib/mag-models";
static std::string g_run_dir = "/run/mag-models";
static std::string g_lib_dir = "/usr/local/lib/mag-models/";

static void logf(const std::string &line) { std::cerr << line << std::endl; }

static std::string read_file(const std::string &path, size_t cap = 1 << 20) {
  std::ifstream f(path, std::ios::binary);
  if (!f) return "";
  std::string s((std::istreambuf_iterator<char>(f)), {});
  if (s.size() > cap) s.resize(cap);
  return s;
}

static bool sync_parent(const std::string &path) {
  const auto parent = path.substr(0, path.find_last_of('/'));
  int fd = open(parent.c_str(), O_RDONLY | O_DIRECTORY | O_CLOEXEC);
  if (fd < 0) return false;
  const bool ok = fsync(fd) == 0;
  close(fd);
  return ok;
}

static bool write_atomic(const std::string &path, const std::string &body, mode_t mode = 0644, bool durable = false) {
  const std::string tmp = path + ".tmp";
  int fd = open(tmp.c_str(), O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC, mode);
  if (fd < 0) return false;
  size_t off = 0;
  while (off < body.size()) {
    ssize_t n = write(fd, body.data() + off, body.size() - off);
    if (n <= 0) { close(fd); unlink(tmp.c_str()); return false; }
    off += (size_t)n;
  }
  if (fchmod(fd, mode) != 0 || (durable && fsync(fd) != 0)) { close(fd); unlink(tmp.c_str()); return false; }
  close(fd);
  if (rename(tmp.c_str(), path.c_str()) != 0) { unlink(tmp.c_str()); return false; }
  return !durable || sync_parent(path);
}

static std::string trim(std::string s) {
  auto a = s.find_first_not_of(" \t\r\n\""), b = s.find_last_not_of(" \t\r\n\"");
  return a == std::string::npos ? "" : s.substr(a, b - a + 1);
}

static std::string lower(std::string s) {
  for (auto &c : s) c = (char)tolower((unsigned char)c);
  return s;
}

// fork/exec without a shell; stdout+stderr captured (bounded).
static int run(const std::vector<std::string> &argv, std::string *out = nullptr, int timeout_s = 30) {
  int p[2];
  if (pipe2(p, O_CLOEXEC)) return -1;
  pid_t pid = fork();
  if (pid < 0) { close(p[0]); close(p[1]); return -1; }
  if (pid == 0) {
    dup2(p[1], 1); dup2(p[1], 2);
    int devnull = open("/dev/null", O_RDONLY);
    if (devnull >= 0) dup2(devnull, 0);
    std::vector<char *> args;
    for (auto &a : argv) args.push_back(const_cast<char *>(a.c_str()));
    args.push_back(nullptr);
    execvp(args[0], args.data());
    _exit(127);
  }
  close(p[1]);
  std::string buf;
  const auto deadline = Clock::now() + std::chrono::seconds(timeout_s);
  char chunk[4096];
  for (;;) {
    fd_set set; FD_ZERO(&set); FD_SET(p[0], &set);
    timeval tv{1, 0};
    int r = select(p[0] + 1, &set, nullptr, nullptr, &tv);
    if (r > 0) {
      ssize_t n = read(p[0], chunk, sizeof chunk);
      if (n <= 0) break;
      if (buf.size() < 65536) buf.append(chunk, (size_t)n);
    } else if (Clock::now() > deadline) {
      kill(pid, SIGKILL);
      break;
    }
  }
  close(p[0]);
  int status = 0;
  waitpid(pid, &status, 0);
  if (out) *out = buf;
  return WIFEXITED(status) ? WEXITSTATUS(status) : 128;
}

// ---------------------------------------------------------------- artifacts
struct Remote {
  bool ok = false;
  uint64_t size = 0;
  std::string sha256;
};

static size_t header_cb(char *data, size_t size, size_t n, void *user) {
  static_cast<std::string *>(user)->append(data, size * n);
  return size * n;
}

// Hugging Face answers a HEAD on /resolve/ with X-Linked-Size (the LFS/Xet
// object size, the Content-Length of the final download) and X-Linked-Etag
// (its SHA256). Plain files answer 200 with Content-Length directly.
static Remote remote_head(const std::string &url) {
  Remote r;
  if (url.empty()) return r;
  CURL *h = curl_easy_init();
  if (!h) return r;
  std::string headers;
  curl_easy_setopt(h, CURLOPT_URL, url.c_str());
  curl_easy_setopt(h, CURLOPT_NOBODY, 1L);
  curl_easy_setopt(h, CURLOPT_FOLLOWLOCATION, 0L);
  curl_easy_setopt(h, CURLOPT_TIMEOUT, 25L);
  curl_easy_setopt(h, CURLOPT_CONNECTTIMEOUT, 10L);
  curl_easy_setopt(h, CURLOPT_PROTOCOLS_STR, "https");
  curl_easy_setopt(h, CURLOPT_USERAGENT, "mag-modeld/1");
  curl_easy_setopt(h, CURLOPT_HEADERFUNCTION, header_cb);
  curl_easy_setopt(h, CURLOPT_HEADERDATA, &headers);
  long code = 0;
  if (curl_easy_perform(h) == CURLE_OK) curl_easy_getinfo(h, CURLINFO_RESPONSE_CODE, &code);
  std::map<std::string, std::string> hd;
  std::istringstream in(headers);
  std::string line;
  while (std::getline(in, line)) {
    auto c = line.find(':');
    if (c == std::string::npos) continue;
    hd[lower(line.substr(0, c))] = trim(line.substr(c + 1));
  }
  auto number = [&](const char *k) -> uint64_t {
    auto it = hd.find(k);
    if (it == hd.end() || it->second.empty() ||
        it->second.find_first_not_of("0123456789") != std::string::npos) return 0;
    return std::stoull(it->second);
  };
  auto hex64 = [](const std::string &s) {
    return s.size() == 64 && s.find_first_not_of("0123456789abcdef") == std::string::npos;
  };
  if (code >= 200 && code < 400) {
    r.size = number("x-linked-size");
    if (hex64(hd["x-linked-etag"])) r.sha256 = hd["x-linked-etag"];
    if (!r.size && code == 200) r.size = number("content-length");
    if (!r.size && code >= 300) {
      // No linked size: follow the redirect and take the final Content-Length.
      curl_easy_setopt(h, CURLOPT_FOLLOWLOCATION, 1L);
      curl_easy_setopt(h, CURLOPT_MAXREDIRS, 5L);
      headers.clear();
      curl_off_t len = -1;
      if (curl_easy_perform(h) == CURLE_OK &&
          curl_easy_getinfo(h, CURLINFO_CONTENT_LENGTH_DOWNLOAD_T, &len) == CURLE_OK && len > 0)
        r.size = (uint64_t)len;
    }
    r.ok = r.size > 0;
  }
  curl_easy_cleanup(h);
  return r;
}

// Is any process holding this file open? A running wget/curl is the
// downloader; a second writer on the same file would corrupt it.
static bool has_open_handle(const std::string &path) {
  struct stat want{};
  if (stat(path.c_str(), &want)) return false;
  DIR *proc = opendir("/proc");
  if (!proc) return false;
  bool found = false;
  const pid_t self = getpid();
  while (auto *e = readdir(proc)) {
    if (!isdigit((unsigned char)e->d_name[0])) continue;
    if (atoi(e->d_name) == self) continue;
    const std::string fds = std::string("/proc/") + e->d_name + "/fd";
    DIR *d = opendir(fds.c_str());
    if (!d) continue;
    while (auto *f = readdir(d)) {
      if (f->d_name[0] == '.') continue;
      struct stat st{};
      if (stat((fds + "/" + f->d_name).c_str(), &st)) continue;
      if (st.st_dev == want.st_dev && st.st_ino == want.st_ino) { found = true; break; }
    }
    closedir(d);
    if (found) break;
  }
  closedir(proc);
  return found;
}

struct Artifact {
  std::string kind, path, url, pinned_sha, local_dir;
  bool built = false; // no GGUF published: fetch.sh converts the pinned weights (build-draft.sh)
  uint64_t pinned_size = 0;
  bool configured = false, local_file = false, required = false;

  Remote remote;
  Clock::time_point remote_checked{};
  bool remote_tried = false;

  Clock::time_point last_fetch{};
  bool fetched_once = false;

  bool exists = false;
  uint64_t size = 0;
  time_t mtime = 0;
  std::deque<std::pair<Clock::time_point, uint64_t>> samples;
  Clock::time_point last_growth = Clock::now();
  bool writer = false;

  enum Verify { UNKNOWN, RUNNING, OK, BAD } verify = UNKNOWN;
  std::shared_ptr<std::atomic<uint64_t>> hashed = std::make_shared<std::atomic<uint64_t>>(0);
  std::shared_ptr<std::atomic<int>> verify_result = std::make_shared<std::atomic<int>>(0); // 0 running, 1 ok, 2 bad
  std::string verify_detail;
  uint64_t verify_size = 0;
  time_t verify_mtime = 0;

  bool local() const { return local_file || !local_dir.empty(); }
  uint64_t expected() const {
    if (remote.ok) return remote.size;
    if (pinned_size || !local()) return pinned_size;
    return size;
  }
  std::string expected_sha() const { return !remote.sha256.empty() ? remote.sha256 : pinned_sha; }
  bool complete() const { return exists && expected() > 0 && size == expected(); }
  double rate() const {
    if (samples.size() < 2) return 0;
    const double dt = std::chrono::duration<double>(samples.back().first - samples.front().first).count();
    return dt > 1 ? (double)(samples.back().second - samples.front().second) / dt : 0;
  }
};

static std::string stamp_path(const std::string &bot, const Artifact &a, const char *suffix) {
  return g_state_dir + "/" + bot + "." + a.kind + "." + suffix;
}

// A locally provisioned model has no download URL. Accept a single regular
// Q6 GGUF and reject ambiguous directories and split GGUFs.
static std::string local_gguf(const std::string &dir) {
  namespace fs = std::filesystem;
  static const std::regex q6("(^|[-_.])q6(_k(_[a-z]+)?)?([-_.]|$)", std::regex::icase);
  static const std::regex split("-[0-9]+-of-[0-9]+$", std::regex::icase);
  std::error_code ec;
  std::string path;
  for (fs::directory_iterator it(dir, ec), end; !ec && it != end; it.increment(ec)) {
    const fs::path file = it->path();
    if (file.extension() != ".gguf" || !std::regex_search(file.stem().string(), q6)) continue;
    if (!fs::is_regular_file(it->symlink_status(ec)) ||
        std::regex_search(file.stem().string(), split) || !path.empty()) return "";
    path = file.string();
  }
  return ec ? "" : path;
}

static void observe(Artifact &a) {
  struct stat st{};
  const uint64_t before = a.size;
  a.exists = stat(a.path.c_str(), &st) == 0 && S_ISREG(st.st_mode);
  a.size = a.exists ? (uint64_t)st.st_size : 0;
  a.mtime = a.exists ? st.st_mtime : 0;
  const auto now = Clock::now();
  if (a.size != before) a.last_growth = now;
  a.samples.emplace_back(now, a.size);
  while (a.samples.size() > 2 && now - a.samples.front().first > std::chrono::seconds(90))
    a.samples.pop_front();
}

static void verify_async(const std::string &bot, Artifact &a) {
  a.verify = Artifact::RUNNING;
  a.verify_size = a.size;
  a.verify_mtime = a.mtime;
  a.hashed->store(0);
  a.verify_result->store(0);
  const std::string want = a.expected_sha();
  auto hashed = a.hashed;
  auto result = a.verify_result;
  const std::string path = a.path, ok_stamp = stamp_path(bot, a, "ok"), bad_stamp = stamp_path(bot, a, "bad");
  const uint64_t size = a.size;
  const bool local = a.local();
  const time_t mtime = a.mtime;
  std::thread([=] {
    std::string got = "-";
    bool ok = true;
    if (local) {
      std::ifstream file(path, std::ios::binary);
      char header[24];
      ok = file.read(header, sizeof header) && std::memcmp(header, "GGUF", 4) == 0;
    }
    if (ok && !want.empty()) {
      ok = false;
      int fd = open(path.c_str(), O_RDONLY | O_CLOEXEC);
      EVP_MD_CTX *ctx = EVP_MD_CTX_new();
      if (fd >= 0 && ctx && EVP_DigestInit_ex(ctx, EVP_sha256(), nullptr) == 1) {
        posix_fadvise(fd, 0, 0, POSIX_FADV_SEQUENTIAL);
        std::vector<unsigned char> buf(8 << 20);
        ssize_t n;
        while (!g_stop && (n = read(fd, buf.data(), buf.size())) > 0) {
          EVP_DigestUpdate(ctx, buf.data(), (size_t)n);
          hashed->fetch_add((uint64_t)n);
        }
        unsigned char md[EVP_MAX_MD_SIZE];
        unsigned len = 0;
        if (!g_stop && EVP_DigestFinal_ex(ctx, md, &len) == 1) {
          static const char *hex = "0123456789abcdef";
          got.clear();
          for (unsigned i = 0; i < len; i++) { got += hex[md[i] >> 4]; got += hex[md[i] & 15]; }
          ok = got == want;
        }
      }
      if (ctx) EVP_MD_CTX_free(ctx);
      if (fd >= 0) close(fd);
      if (g_stop) return;
    }
    const std::string line = std::to_string(size) + " " + std::to_string((long long)mtime) + " " + got + (local ? " " + path : "") + "\n";
    if (ok) {
      unlink(bad_stamp.c_str());
      write_atomic(ok_stamp, line);
    } else {
      write_atomic(bad_stamp, line);
    }
    result->store(ok ? 1 : 2);
  }).detach();
}

// True when a stamp records exactly this file (size and mtime).
static bool stamp_matches(const std::string &path, const Artifact &a, bool verified) {
  std::istringstream in(read_file(path, 256));
  uint64_t size = 0;
  long long mtime = 0;
  if (!(in >> size >> mtime) || size != a.size || mtime != (long long)a.mtime) return false;
  if (!a.local()) return true;
  std::string hash, file;
  in >> hash;
  std::getline(in >> std::ws, file);
  return file == a.path &&
         (!verified || a.pinned_sha.empty() || hash == a.pinned_sha);
}

// ---------------------------------------------------------------------- bots
struct Unit {
  std::string active, sub, result, freezer;
  long long since_us = 0;
};

static Unit unit_state(const std::string &unit) {
  Unit u;
  std::string out;
  run({g_systemctl, "show", unit, "-p", "ActiveState", "-p", "SubState", "-p", "Result",
       "-p", "FreezerState", "-p", "ActiveEnterTimestampMonotonic"}, &out, 10);
  std::istringstream in(out);
  std::string line;
  while (std::getline(in, line)) {
    auto eq = line.find('=');
    if (eq == std::string::npos) continue;
    const std::string k = line.substr(0, eq), v = line.substr(eq + 1);
    if (k == "ActiveState") u.active = v;
    else if (k == "SubState") u.sub = v;
    else if (k == "Result") u.result = v;
    else if (k == "FreezerState") u.freezer = v;
    else if (k == "ActiveEnterTimestampMonotonic") u.since_us = atoll(v.c_str());
  }
  return u;
}

// 200 = ready, 503 = loading, 0 = no listener yet.
static int health(int port) {
  int fd = socket(AF_INET, SOCK_STREAM | SOCK_CLOEXEC, 0);
  if (fd < 0) return 0;
  timeval tv{2, 0};
  setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof tv);
  setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &tv, sizeof tv);
  sockaddr_in a{};
  a.sin_family = AF_INET;
  a.sin_port = htons((uint16_t)port);
  inet_pton(AF_INET, "127.0.0.1", &a.sin_addr);
  int code = 0;
  if (connect(fd, (sockaddr *)&a, sizeof a) == 0) {
    const char req[] = "GET /health HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n";
    if (send(fd, req, sizeof req - 1, MSG_NOSIGNAL) > 0) {
      // Read to EOF (bounded) so the server never sees a reset mid-reply.
      std::string reply;
      char buf[1024];
      ssize_t n;
      while (reply.size() < 8192 && (n = recv(fd, buf, sizeof buf, 0)) > 0) reply.append(buf, (size_t)n);
      if (reply.size() > 12) code = atoi(reply.c_str() + 9);
    }
  }
  close(fd);
  return code;
}

struct Bot {
  std::string gpu_runtime, gpu_variant, active_gpu_variant;
  std::string id, label, unit, spec_hash, thinking_control, active_spec_hash;
  int port = 0, numa = 0, ctx = 0, cpu_weight = 0, room_ctx = 0;
  Val hardware_profiles;
  std::string hardware_profile, active_hardware_profile, base_spec_hash;
  Artifact model, draft, mmproj; // weights; optional drafter; optional vision projector

  std::string state = "unknown", detail;
  std::string state_seen;  // the state state_since belongs to
  time_t state_since = 0;  // since when the bot is in its state: "loading" for 80 minutes is something else than for 30 seconds
  bool ever_ready = false;       // since the current unit start
  bool observed_start = false;
  Clock::time_point model_verified_at{};
  bool model_verified_seen = false;
  Clock::time_point last_start{};
  bool started_once = false;
  time_t ready_since = 0;
  long long process_us = 0;      // when the unit of the server that is ready became active (monotonic)
  bool restart_pending = false, draft_active = false, mmproj_active = false;
};

static std::string sha256_hex(const std::string &s);

static bool hardware_id(const std::string &id) {
  return !id.empty() && id.size() <= 24 &&
    std::all_of(id.begin(), id.end(), [](unsigned char c) {
      return (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') || c == '-';
    });
}

static bool valid_hardware(const Val &profiles, const std::string &id) {
  const Val *p = hardware_id(id) ? profiles.find(id) : nullptr;
  if (!p || !p->isObj()) return false;
  const Val *ctx = p->find("ctx"), *room = p->find("room_ctx");
  const Val *devices = p->find("devices"), *label = p->find("label");
  return ctx && room && ctx->asNum() >= 8192 && ctx->asNum() <= 524288 &&
         room->asNum() > 0 && room->asNum() < ctx->asNum() &&
         devices && devices->isArr() && devices->size() >= 1 && devices->size() <= 4 &&
         label && !label->asStr().empty();
}

static std::string hardware_path(const std::string &bot) {
  return g_state_dir + "/" + bot + ".hardware";
}

static std::string selected_hardware(const Val &spec, const std::string &bot) {
  const auto *profiles = spec.find("hardware_profiles");
  const auto *def = spec.find("default_hardware_profile");
  if (!profiles || !profiles->isObj() || !def) return "";
  const auto path = hardware_path(bot);
  const auto id = access(path.c_str(), F_OK) == 0 ? trim(read_file(path, 64)) : def->asStr();
  return valid_hardware(*profiles, id) ? id : "";
}

static std::string hardware_hash(const std::string &base, const std::string &id) {
  return id.empty() ? base : sha256_hex(base + "\n" + id);
}

static bool configure_hardware(Bot &b, const std::string &id) {
  if (!valid_hardware(b.hardware_profiles, id)) return false;
  b.hardware_profile = id;
  const Val &profile = *b.hardware_profiles.find(id);
  b.ctx = (int)profile.find("ctx")->asNum();
  b.room_ctx = (int)profile.find("room_ctx")->asNum();
  b.spec_hash = hardware_hash(b.base_spec_hash, id);
  return true;
}

static bool flag(const std::string &bot, const char *name) {
  return access((g_state_dir + "/" + bot + "." + name).c_str(), F_OK) == 0;
}
static void set_flag(const std::string &bot, const char *name, bool on) {
  const std::string p = g_state_dir + "/" + bot + "." + name;
  if (on) {
    if (!write_atomic(p, "1\n", 0644, true)) logf("Cannot persist " + p);
  } else if (unlink(p.c_str()) == 0 && !sync_parent(p)) logf("Cannot persist removal of " + p);
}

static void track(const std::string &bot, Artifact &a) {
  if (!a.configured) return;
  if (!a.local_dir.empty() && a.path.empty()) a.path = local_gguf(a.local_dir);
  observe(a);
  const auto now = Clock::now();
  // Remote facts are needed only while the file is not known to be good.
  const bool stamped = a.exists && stamp_matches(stamp_path(bot, a, "ok"), a, true);
  if (stamped) {
    a.verify = Artifact::OK;
    return;
  }
  if (!a.remote_tried || (!a.remote.ok && now - a.remote_checked > std::chrono::minutes(5)) ||
      (a.remote.ok && !a.complete() && now - a.remote_checked > std::chrono::minutes(30))) {
    Remote r = remote_head(a.url);
    a.remote_tried = true;
    a.remote_checked = now;
    if (r.ok) {
      if (a.pinned_size && r.size != a.pinned_size)
        logf(bot + "/" + a.kind + ": Hugging Face size " + std::to_string(r.size) +
             " differs from pinned " + std::to_string(a.pinned_size) + "; using Hugging Face");
      a.remote = r;
    }
  }
  if (a.verify == Artifact::RUNNING) {
    const int res = a.verify_result->load();
    if (res == 1) {
      a.verify = Artifact::OK;
      logf(bot + "/" + a.kind + ": verified " + a.path);
    } else if (res == 2) {
      a.verify = Artifact::BAD;
      a.verify_detail = !a.local() ? "SHA256 stimmt nicht mit Hugging Face überein" : "Lokale GGUF-Datei ist ungültig";
      logf(bot + "/" + a.kind + ": verification failed: " + a.path);
    }
    return;
  }
  if (a.verify == Artifact::BAD || a.verify == Artifact::OK) {
    // A changed file (new download) gets a new verdict.
    if (a.size == a.verify_size && a.mtime == a.verify_mtime) return;
    a.verify = Artifact::UNKNOWN;
  }
  if (a.exists && stamp_matches(stamp_path(bot, a, "bad"), a, false)) {
    a.verify = Artifact::BAD;
    a.verify_size = a.size;
    a.verify_mtime = a.mtime;
    a.verify_detail = !a.local() ? "SHA256 stimmt nicht mit Hugging Face überein" : "Lokale GGUF-Datei ist ungültig";
    return;
  }
  a.writer = a.exists && !a.complete() ? has_open_handle(a.path) : false;
  if (a.complete() && now - a.last_growth > std::chrono::seconds(4) && !has_open_handle(a.path))
    verify_async(bot, a);
}

static Val artifact_json(const Artifact &a) {
  Val v = Val::object();
  v["bytes"] = (double)a.size;
  v["total"] = (double)a.expected();
  const double rate = a.rate();
  v["rate"] = rate;
  if (rate > 1 && a.expected() > a.size) v["eta"] = (double)(a.expected() - a.size) / rate;
  if (a.verify == Artifact::RUNNING && a.verify_size)
    v["verified"] = (double)a.hashed->load() / (double)a.verify_size;
  v["ok"] = a.verify == Artifact::OK;
  return v;
}

static void systemctl(const std::string &verb, const std::string &unit) {
  std::vector<std::string> args{g_systemctl, verb};
  if (verb == "start" || verb == "stop" || verb == "restart") args.push_back("--no-block");
  args.push_back(unit);
  std::string out;
  const int rc = run(args, &out, 30);
  logf("systemctl " + verb + " " + unit + (rc ? " -> " + std::to_string(rc) + " " + trim(out) : ""));
}

static void thaw_if_frozen(const std::string &unit) {
  const std::string state = unit_state(unit).freezer;
  if (state == "frozen" || state == "freezing") systemctl("thaw", unit);
}

// A room crash or a failed unlink relinquishes background priority when
// the lease expires. Only this bot's service competes at the lower weight.
static void update_cpu_weight(Bot &b) {
  struct stat st{};
  const auto path = g_state_dir + "/control/" + b.id + ".background";
  const auto now = time(nullptr);
  const bool background = lstat(path.c_str(), &st) == 0 && S_ISREG(st.st_mode) &&
                          st.st_mtime <= now && now - st.st_mtime < 15;
  const int weight = background ? 10 : 100;
  if (weight == b.cpu_weight) return;
  std::string out;
  if (run({g_systemctl, "set-property", "--runtime", b.unit, "CPUWeight=" + std::to_string(weight)}, &out, 10) == 0)
    b.cpu_weight = weight;
  else
    logf(b.id + ": cannot set CPUWeight: " + trim(out));
}

static bool journal_present() {
  struct stat st{};
  return lstat((g_lib_dir + "maya-qualification.json").c_str(), &st) == 0;
}

static bool stale_recovery() {
  if (!journal_present()) return false;
  Val txn;
  const auto boot = trim(read_file("/proc/sys/kernel/random/boot_id", 128));
  return boot.empty() || !mj::parse(read_file(g_lib_dir + "maya-qualification.json", 4 << 20), txn) ||
    !txn.find("boot_id") || txn.find("boot_id")->asStr() != boot;
}

static bool orphaned_qualification() {
  if (!journal_present()) return false;
  Val txn;
  if (!mj::parse(read_file(g_lib_dir + "maya-qualification.json", 4 << 20), txn) ||
      !txn.find("kind") || txn.find("kind")->asStr() != "qualification" ||
      !txn.find("boot_id") ||
      txn.find("boot_id")->asStr() != trim(read_file("/proc/sys/kernel/random/boot_id", 128))) return false;
  const auto *pid = txn.find("owner_pid"), *start = txn.find("owner_start");
  if (!pid || !start) return false; // legacy journal needs explicit recovery
  const auto n = pid->asNum();
  if (n < 2 || n > 4194304 || n != static_cast<int>(n) || start->asStr().empty()) return false;
  const auto stat = read_file("/proc/" + std::to_string(static_cast<int>(n)) + "/stat", 8192);
  const auto close = stat.rfind(')');
  if (close == std::string::npos) return true;
  std::istringstream fields(stat.substr(close + 1));
  std::string value;
  for (int i = 0; i <= 19; ++i) {
    if (!(fields >> value)) return true;
    if (i == 0 && (value == "Z" || value == "X" || value == "x")) return true;
  }
  return value != start->asStr();
}

static Val switch_status() {
  Val status;
  if (!mj::parse(read_file(g_state_dir + "/qwen.switch-status.json", 4096), status) ||
      !status.find("boot_id") ||
      status.find("boot_id")->asStr() != trim(read_file("/proc/sys/kernel/random/boot_id", 128)))
    return Val::object();
  return status;
}

static bool recovery_blocked() {
  if (stale_recovery() || orphaned_qualification()) return true;
  if (!journal_present()) return false;
  Val txn;
  if (!mj::parse(read_file(g_lib_dir + "maya-qualification.json", 4 << 20), txn)) return true;
  if (!txn.find("kind") || txn.find("kind")->asStr() != "switch") return false;
  const Val status = switch_status();
  return status.find("status") && status.find("status")->asStr() == "failed" &&
    txn.find("target_mode") && status.find("mode") &&
    txn.find("target_mode")->asStr() == status.find("mode")->asStr();
}

static bool registered_maya() {
  struct stat st{};
  return lstat((g_lib_dir + "maya-registered.json").c_str(), &st) == 0 && S_ISREG(st.st_mode);
}

static void apply_control(Bot &b, const std::string &verb) {
  logf(b.id + ": control " + verb);
  if (b.id == "qwen" && (stale_recovery() || orphaned_qualification())) return;
  if (verb == "mode:maya" || verb == "mode:qwen") {
    if (b.id != "qwen" || b.gpu_runtime.empty() || journal_present()) return;
    if (verb == "mode:maya" && (b.gpu_variant == "maya-glm53" || !registered_maya())) return;
    if (verb == "mode:qwen" && b.gpu_variant != "maya-glm53") return;
    const Val status = switch_status();
    if (status.find("status") && status.find("status")->asStr() == "switching") return;
    systemctl("start", verb == "mode:maya" ? "mag-maya-switch@maya.service" : "mag-maya-switch@qwen.service");
    return;
  }
  if (verb.rfind("hw:", 0) == 0) {
    const std::string id = verb.substr(3);
    if (b.gpu_variant != "maya-glm53" || !valid_hardware(b.hardware_profiles, id)) {
      logf(b.id + ": rejected hardware profile " + id);
      return;
    }
    if (id == b.hardware_profile) return;
    if (!write_atomic(hardware_path(b.id), id + "\n", 0644, true) || !configure_hardware(b, id)) {
      logf(b.id + ": could not persist hardware profile");
      return;
    }
    b.ever_ready = false;
    b.started_once = false;
    // The existing systemd job performs the stop before the new guarded
    // process starts. A deliberately switched-off bot remains off.
    if (!flag(b.id, "stopped")) {
      thaw_if_frozen(b.unit);
      systemctl("reset-failed", b.unit);
      systemctl("restart", b.unit);
    }
    return;
  }
  if (verb == "stop") {
    set_flag(b.id, "stopped", true);
    thaw_if_frozen(b.unit);
    systemctl("stop", b.unit);
  } else if (verb == "start") {
    set_flag(b.id, "stopped", false);
    thaw_if_frozen(b.unit);
    systemctl("reset-failed", b.unit);
    b.started_once = false;
  } else if (verb == "restart") {
    set_flag(b.id, "stopped", false);
    thaw_if_frozen(b.unit);
    systemctl("reset-failed", b.unit);
    systemctl("restart", b.unit);
    b.ever_ready = false;
  } else if (verb == "freeze") {
    if (b.gpu_runtime.empty()) systemctl("freeze", b.unit); // A GPU process must always be able to yield to Idol.
  } else if (verb == "thaw") {
    thaw_if_frozen(b.unit);
  }
}

// Control files are written by the unprivileged room: regular files only,
// never followed, never blocked on, content from a fixed verb list.
static void read_control(std::map<std::string, Bot> &bots) {
  const std::string dir = g_state_dir + "/control";
  for (auto &kv : bots) {
    const std::string path = dir + "/" + kv.first;
    int fd = open(path.c_str(), O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC);
    if (fd < 0) continue;
    struct stat st{};
    char buf[32] = {0};
    std::string verb;
    if (fstat(fd, &st) == 0 && S_ISREG(st.st_mode) && read(fd, buf, sizeof buf - 1) > 0) verb = trim(buf);
    close(fd);
    unlink(path.c_str());
    if (verb.rfind("hw:", 0) == 0 || verb == "mode:maya" || verb == "mode:qwen") apply_control(kv.second, verb);
    else for (const char *ok : {"start", "stop", "restart", "freeze", "thaw"})
      if (verb == ok) apply_control(kv.second, verb);
  }
}

static void step(Bot &b) {
  const bool maya = b.gpu_variant == "maya-glm53";
  // Maya's pinned, complete pack manifest is checked by the launcher before
  // loading. The generic single-GGUF verifier would rehash the first shard
  // and overwrite the other backend's verification stamp on every switch.
  if (maya) { observe(b.model); b.model.verify = Artifact::UNKNOWN; }
  else track(b.id, b.model);
  track(b.id, b.draft);
  track(b.id, b.mmproj);
  const auto now = Clock::now();
  const Unit u = unit_state(b.unit);
  if (u.active == "deactivating") {
    b.state = "unloading";
    b.detail.clear();
    return; // systemd still owns the stop/restart job
  }
  const bool running = u.active == "active" || u.active == "activating" || u.active == "reloading";
  if (running) update_cpu_weight(b);
  else b.cpu_weight = 0;
  b.detail.clear();
  b.draft_active = false;
  b.mmproj_active = false;
  b.restart_pending = false;
  b.active_spec_hash.clear();
  b.active_gpu_variant.clear();
  b.active_hardware_profile.clear();

  // Resume a download nobody is working on: one file at a time, only when
  // no process has it open (a second writer would corrupt it), and the
  // optional drafter and vision projector only once the model itself is complete.
  // A host that must not download (a trial install: /etc/mag-stack/no-model-download)
  // leaves every model missing.
  for (Artifact *a : {&b.model, &b.draft, &b.mmproj}) {
    if (!g_auto_download || access("/etc/mag-stack/no-model-download", F_OK) == 0) break;
    if (!a->configured || a->local() || (a->url.empty() && !a->built) || a->complete() || a->verify == Artifact::OK) continue;
    if (a != &b.model && b.model.verify != Artifact::OK) break;
    if (a->exists && a->expected() && a->size > a->expected()) continue; // never touch an oversized file
    if (now - a->last_growth < std::chrono::seconds(g_quiet_s)) break;
    if (a->fetched_once && now - a->last_fetch < std::chrono::minutes(5)) break;
    const std::string unit = "mag-model-fetch@" + b.id + "-" + a->kind + ".service";
    const std::string active = unit_state(unit).active;
    if (active == "active" || active == "activating") break;
    if (a->exists && has_open_handle(a->path)) break;
    systemctl("reset-failed", unit);
    systemctl("start", unit);
    a->fetched_once = true;
    a->last_fetch = now;
    break;
  }

  const Artifact &m = b.model;
  if (m.verify == Artifact::OK && !b.model_verified_seen) {
    b.model_verified_seen = true;
    b.model_verified_at = now;
  }
  if (m.verify != Artifact::OK) b.model_verified_seen = false;

  if (running) {
    const std::string spec = trim(read_file(g_state_dir + "/slots/" + b.id + "/.spec", 256));
    b.draft_active = spec.find("draft=0") == std::string::npos && spec.find("draft=") != std::string::npos;
    b.mmproj_active = spec.find("mmproj=0") == std::string::npos && spec.find("mmproj=") != std::string::npos;
    b.restart_pending = !spec.empty() && spec.compare(0, b.spec_hash.size(), b.spec_hash) != 0;
    if (spec.size() > 64 && spec[64] == ' ') {
      b.active_spec_hash = spec.substr(0,64);
      if (spec.find(" runtime=gfx906-dev-v2") != std::string::npos) b.active_gpu_variant = "gfx906-dev-v2";
      else if (spec.find(" runtime=maya-glm53") != std::string::npos) {
        b.active_gpu_variant = "maya-glm53";
        const auto hw = spec.find(" hw=");
        if (hw != std::string::npos) {
          const auto id = trim(spec.substr(hw + 4));
          if (valid_hardware(b.hardware_profiles, id)) b.active_hardware_profile = id;
        }
      } else b.active_gpu_variant = "upstream";
    }
    if (u.sub == "auto-restart") {
      // Change the next launch only while systemd is waiting after an actual
      // failure. A restart counter on a running unit describes past failures.
      if (b.gpu_variant != "maya-glm53" && b.observed_start && !b.ever_ready && u.result != "success" &&
          (b.draft_active || (b.mmproj_active && !b.mmproj.required))) {
        const char *part = b.mmproj_active && !b.mmproj.required ? "mmproj.off" : "draft.off";
        if (!flag(b.id, part)) {
          logf(b.id + ": startup failed; disabling " + part + " for the next launch");
          set_flag(b.id, part, true);
        }
      }
      b.state = "loading";
      return;
    }
    b.observed_start = u.active == "active";
    if (u.freezer == "frozen") {
      b.state = "paused";
    } else {
      long long generation = u.since_us;
      std::string gpu_state;
      if (!b.gpu_runtime.empty()) {
        std::istringstream status(read_file(g_state_dir + "/slots/" + b.id + "/.gpu", 128));
        generation = 0;
        status >> gpu_state >> generation;
      }
      const int code = u.active == "active" && (b.gpu_runtime.empty() || generation > 0) ? health(b.port) : 0;
      // A software deploy changes the launch hash, not the live engine.
      // Keep the existing matching Maya process usable; report restart_pending.
      // During a model transaction require the exact new launch identity.
      const bool maya_running = b.active_gpu_variant == "maya-glm53" &&
                                !b.active_hardware_profile.empty() && b.active_hardware_profile == b.hardware_profile &&
                                !b.active_spec_hash.empty() &&
                                (b.active_spec_hash == b.spec_hash || !journal_present());
      if (code == 200 && (b.gpu_variant != "maya-glm53" || maya_running)) {
        if (b.state != "ready") b.ready_since = time(nullptr);
        b.state = "ready";
        if (maya && b.active_spec_hash == b.spec_hash) b.model.verify = Artifact::OK;
        b.ever_ready = true;
        b.process_us = generation;
      } else {
        b.state = gpu_state == "waiting" ? "waiting_gpu" : "loading";
      }
    }
    return;
  }
  b.ever_ready = false;
  b.observed_start = false;

  // During a backend transaction a confirmed stopped unit must be reported
  // as stopped even while its newly selected artifact is being verified.
  if (b.id == "qwen" && journal_present() && flag(b.id, "stopped")) { b.state = "stopped"; return; }
  if (m.verify == Artifact::BAD) { b.state = "corrupt"; b.detail = m.verify_detail; return; }
  if (m.exists && m.expected() && m.size > m.expected()) {
    b.state = "corrupt";
    b.detail = "Datei ist größer als bei Hugging Face";
    return;
  }
  if (maya && !m.complete()) {
    b.state = m.exists ? "corrupt" : "missing";
    b.detail = "Maya GGUF fehlt oder hat falsche Größe";
    return;
  }
  if (!maya && m.verify == Artifact::RUNNING) { b.state = "verifying"; return; }
  if (!maya && m.verify != Artifact::OK) {
    // Say what is really the matter: a file nobody fetches is missing, not loading.
    const bool fetches = g_auto_download && !m.url.empty() && access("/etc/mag-stack/no-model-download", F_OK) != 0;
    b.state = m.writer || (m.exists && fetches) ? "downloading" : "missing";
    if (!m.local_dir.empty()) b.detail = "Erwartet eine einzelne lokale Q6-GGUF-Datei in " + m.local_dir;
    else if (!m.exists && !m.writer) b.detail = "Datei fehlt: " + m.path + (m.url.empty() ? " (keine Download-URL)" : fetches ? "" : " (automatischer Download ist aus)");
    else if (!m.writer && !fetches) b.detail = "Datei unvollständig, niemand lädt sie: " + m.path;
    else if (!m.expected()) b.detail = "Größe bei Hugging Face noch nicht bekannt";
    else if (!m.writer && now - m.last_growth > std::chrono::seconds(g_quiet_s))
      b.detail = "Download wird fortgesetzt";
    return;
  }
  if (flag(b.id, "stopped")) { b.state = "stopped"; return; }
  if (b.gpu_variant == "maya-glm53" && b.hardware_profile.empty()) {
    b.state = "failed";
    b.detail = "Kein gültiges Hardwareprofil gewählt";
    return;
  }
  if (!b.gpu_runtime.empty() && access(b.gpu_runtime.c_str(), X_OK) != 0) {
    b.state = "waiting_runtime";
    b.detail = b.gpu_variant == "maya-glm53" ? "Maya gfx906 fehlt oder wird gebaut" : "llama.cpp für gfx906 fehlt oder wird gebaut";
    return;
  }
  // Give a provisioned local projector time to get its stamp on first start.
  const Artifact &p = b.mmproj;
  if (p.required && (p.verify != Artifact::OK || flag(b.id, "mmproj.off"))) {
    b.state = p.verify == Artifact::BAD ? "corrupt" : p.exists ? "verifying" : "missing";
    if (flag(b.id, "mmproj.off")) b.state = "failed";
    b.detail = "Benötigter Vision-Projektor ist nicht verfügbar: " + p.path;
    return;
  }
  if (p.local_file && p.exists && (p.verify == Artifact::UNKNOWN || p.verify == Artifact::RUNNING) &&
      !flag(b.id, "mmproj.off") && now - b.model_verified_at < std::chrono::seconds(20)) {
    b.state = "verifying";
    return;
  }
  // The optional drafter usually completes moments after the model (same
  // download chain). Give it a few minutes instead of restarting later.
  const Artifact &d = b.draft;
  if (d.configured && d.verify != Artifact::OK && d.verify != Artifact::BAD && !flag(b.id, "draft.off")) {
    const bool moving = d.writer || d.verify == Artifact::RUNNING ||
                        (d.exists && now - d.last_growth < std::chrono::minutes(2));
    if (moving && now - b.model_verified_at < std::chrono::minutes(10)) {
      b.state = "downloading";
      b.detail = "Modell fertig, Drafter folgt";
      return;
    }
  }
  if (u.active == "failed") {
    b.state = "failed";
    b.detail = "Start fehlgeschlagen (" + u.result + ")";
    if (b.gpu_variant == "maya-glm53") {
      const auto detail = trim(read_file(g_state_dir + "/slots/" + b.id + "/.maya-error", 512));
      if (!detail.empty()) b.detail += ": " + detail;
    }
    // StartLimit hit or a hard error: try again every 10 minutes.
    if (b.started_once && now - b.last_start < std::chrono::minutes(10)) return;
    systemctl("reset-failed", b.unit);
  }
  if (b.started_once && now - b.last_start < std::chrono::seconds(20)) {
    if (b.state != "failed") b.state = "loading";
    return;
  }
  systemctl("start", b.unit);
  b.started_once = true;
  b.last_start = now;
  b.state = "loading";
}

// The room saves one small slot file per bot and day (the evaluated system
// prefix). Older ones are of no use; conversations are never saved to disk.
static void prune_prefix_files(const std::string &bot) {
  const std::string dir = g_state_dir + "/slots/" + bot;
  DIR *d = opendir(dir.c_str());
  if (!d) return;
  const time_t now = time(nullptr);
  while (auto *e = readdir(d)) {
    const std::string name = e->d_name;
    if (name.size() < 12 || name.compare(name.size() - 4, 4, ".bin") != 0) continue;
    struct stat st{};
    const std::string path = dir + "/" + name;
    if (stat(path.c_str(), &st) != 0 || !S_ISREG(st.st_mode)) continue;
    // Slot files of the previous room version could hold a conversation.
    if (name.compare(0, 11, "mag-prefix-") == 0) unlink(path.c_str());
    else if (name.compare(0, 7, "prefix-") == 0 && now - st.st_mtime > 2 * 86400) unlink(path.c_str());
  }
  closedir(d);
}

static Artifact artifact_from(const Val *v, const char *kind) {
  Artifact a;
  a.kind = kind;
  if (!v || !v->isObj()) return a;
  auto s = [&](const char *k) { auto p = v->find(k); return p ? p->asStr() : std::string(); };
  a.path = s("path");
  a.local_dir = s("local_dir");
  if (auto local = v->find("local")) a.local_file = local->asBool();
  if (auto required = v->find("required")) a.required = required->asBool();
  a.url = s("url");
  a.pinned_sha = s("sha256");
  if (auto p = v->find("size")) a.pinned_size = (uint64_t)p->asNum();
  if (auto b = v->find("build")) a.built = b->isObj() && a.pinned_size && !a.pinned_sha.empty();
  a.configured = !a.path.empty() || !a.local_dir.empty();
  return a;
}

static std::string sha256_hex(const std::string &s) {
  unsigned char md[EVP_MAX_MD_SIZE];
  unsigned len = 0;
  EVP_Digest(s.data(), s.size(), md, &len, EVP_sha256(), nullptr);
  static const char *hex = "0123456789abcdef";
  std::string out;
  for (unsigned i = 0; i < len; i++) { out += hex[md[i] >> 4]; out += hex[md[i] & 15]; }
  return out;
}

static void write_status(const std::map<std::string, Bot> &bots) {
  Val root = Val::object();
  root["updated"] = (double)time(nullptr);
  Val list = Val::object();
  for (auto &kv : bots) {
    const Bot &b = kv.second;
    Val v = Val::object();
    v["state"] = b.state;
    if (b.state_since) v["state_since"] = (double)b.state_since;
    v["label"] = b.label;
    v["thinking_control"] = b.thinking_control;
    // The exact weights: file name without directory and ".gguf".
    std::string file = b.model.path.substr(b.model.path.find_last_of('/') + 1);
    if (file.size() > 5 && file.compare(file.size() - 5, 5, ".gguf") == 0) file.resize(file.size() - 5);
    v["file"] = file;
    v["port"] = b.port;
    if (!b.gpu_runtime.empty()) v["gpu"] = "MI50";
    else v["numa"] = b.numa;
    v["ctx"] = b.ctx;
    if (b.id == "qwen" && !b.gpu_runtime.empty()) {
      v["model_mode"] = b.gpu_variant == "maya-glm53" ? "maya" : "qwen";
      v["maya_registered"] = registered_maya();
      v["mode_transaction"] = journal_present();
      if (journal_present()) {
        Val txn;
        if (mj::parse(read_file(g_lib_dir + "maya-qualification.json", 4 << 20), txn))
          if (const Val *kind = txn.find("kind")) v["mode_operation"] = kind->asStr();
      }
      v["mode_switch"] = switch_status();
      v["recovery_required"] = recovery_blocked();
    }
    if (b.gpu_variant == "maya-glm53") {
      v["hardware_profiles"] = b.hardware_profiles;
      v["hardware_profile"] = b.hardware_profile;
      v["hardware_active"] = b.active_hardware_profile;
      v["backend"] = "maya-glm53";
      v["slot_persistence"] = false;
      const Val *active = b.hardware_profiles.find(b.active_hardware_profile);
      v["room_ctx"] = active && active->find("room_ctx") ? active->find("room_ctx")->asNum() : (double)b.room_ctx;
      if (active && active->find("ctx")) v["ctx"] = active->find("ctx")->asNum();
    }
    v["spec_hash"] = b.active_spec_hash.empty() ? b.spec_hash : b.active_spec_hash; // active launch identity for prefix restore
    const std::string slot_variant = b.active_gpu_variant.empty() ? b.gpu_variant : b.active_gpu_variant;
    v["slot_dir"] = g_state_dir + "/slots/" + b.id + (slot_variant == "gfx906-dev-v2" ? "/gfx906-dev-v2" : slot_variant == "maya-glm53" ? "/maya-glm53" : "");
    v["detail"] = b.detail;
    v["model"] = artifact_json(b.model);
    if (b.draft.configured) {
      Val d = artifact_json(b.draft);
      d["active"] = b.draft_active;
      v["draft"] = d;
    }
    if (b.mmproj.configured) {
      Val d = artifact_json(b.mmproj);
      d["active"] = b.mmproj_active;
      v["mmproj"] = d;
    }
    // `since` tells the room which server process a slot belongs to: the
    // moment its unit became active. It stays the same while that process
    // lives, also across a restart of this supervisor
    // and a freeze, and it differs for every new process. The room brings a
    // slot back to its prefix when `since` changes; a value that changed
    // with every start of the supervisor made each bot read its whole
    // conversation again after every deploy.
    if (b.state == "ready") v["since"] = (double)(b.process_us > 0 ? b.process_us : (long long)b.ready_since);
    v["restart_pending"] = b.restart_pending;
    list[kv.first] = v;
  }
  root["bots"] = list;
  write_atomic(g_run_dir + "/status.json", mj::dump(root) + "\n");
}

static int usage() {
  std::cerr << "usage: mag-modeld [--config FILE]\n"
               "       mag-modeld status\n"
               "       mag-modeld ctl <bot> start|stop|restart|freeze|thaw\n"
               "       mag-modeld spec-hash <bot>\n";
  return 64;
}

int main(int argc, char **argv) {
  std::string config = "/usr/local/lib/mag-models/models.json";
  if (const char *e = getenv("MAG_MODELS_CONF")) config = e;
  std::vector<std::string> args(argv + 1, argv + argc);
  if (!args.empty() && args[0] == "--config") {
    if (args.size() < 2) return usage();
    config = args[1];
    args.erase(args.begin(), args.begin() + 2);
  }
  Val conf;
  if (!mj::parse(read_file(config, 4 << 20), conf) || !conf.isObj()) {
    std::cerr << "mag-modeld: cannot read " << config << "\n";
    return 78;
  }
  if (auto p = conf.find("state_dir")) g_state_dir = p->asStr(g_state_dir);
  if (auto p = conf.find("auto_download")) g_auto_download = p->asBool();
  if (const char *e = getenv("MAG_MODELS_RUN")) g_run_dir = e;
  if (const char *e = getenv("MAG_MODELD_SYSTEMCTL")) g_systemctl = e;
  if (const char *e = getenv("MAG_MODELD_QUIET_S")) g_quiet_s = std::max(1, atoi(e));
  int poll_ms = 3000;
  if (const char *e = getenv("MAG_MODELD_POLL_MS")) poll_ms = std::max(100, atoi(e));

  if (!args.empty() && args[0] == "status") {
    std::cout << read_file(g_run_dir + "/status.json");
    return 0;
  }
  if (!args.empty() && args[0] == "ctl") {
    if (args.size() != 3) return usage();
    const Val *bots = conf.find("bots");
    if (!bots || !bots->find(args[1])) { std::cerr << "unknown bot\n"; return 64; }
    return write_atomic(g_state_dir + "/control/" + args[1], args[2] + "\n", 0660) ? 0 : 1;
  }
  const Val *list = conf.find("bots");
  const Val *runtime = conf.find("runtime");
  const std::string rev = runtime && runtime->find("rev") ? runtime->find("rev")->asStr() : "";
  // Identity of a bot's launch configuration; run.sh records it at start.
  // The launcher is part of that identity: changed flags need a restart too.
  const std::string lib = config.substr(0, config.find_last_of('/') + 1);
  g_lib_dir = lib;
  const std::string launcher = read_file(lib + "run.sh");
  const std::string gpu_launcher = read_file(lib + "run-mi50.sh") + read_file(lib + "gpu-guard.py");
  const std::string maya_launcher = read_file(lib + "maya-glm53.py") + read_file(lib + "mi50-topology.py");
  // UI-only thinking capability must not restart a 200-second CPU warmup.
  auto spec_hash = [&](const Val &bot) {
    Val launch = bot;
    if (launch.isObj() && launch.obj)
      launch.obj->erase(std::remove_if(launch.obj->begin(), launch.obj->end(),
        [](const auto &kv) { return kv.first == "thinking_control"; }), launch.obj->end());
    const auto *gpu = bot.find("gpu");
    const auto *variant = bot.find("gpu_runtime_variant");
    const bool maya = variant && variant->asStr() == "maya-glm53";
    return sha256_hex(mj::dump(launch) + "\n" + rev + "\n" +
                      (gpu && gpu->asStr() == "mi50" ? gpu_launcher : launcher) +
                      (maya ? maya_launcher : ""));
  };
  if (args.size() == 2 && args[0] == "hardware-profile") {
    const Val *bot = list ? list->find(args[1]) : nullptr;
    if (!bot) return 78;
    const auto id = selected_hardware(*bot, args[1]);
    if (id.empty()) return 78;
    std::cout << id << "\n";
    return 0;
  }
  if (!args.empty() && args[0] == "spec-hash") {
    const Val *bot = args.size() == 2 && list ? list->find(args[1]) : nullptr;
    if (!bot) return usage();
    const auto hw = selected_hardware(*bot, args[1]);
    if (bot->find("hardware_profiles") && hw.empty()) return 78;
    std::cout << hardware_hash(spec_hash(*bot), hw) << "\n";
    return 0;
  }
  if (args.size() == 2 && args[0] == "model-path") {
    const Val *bot = list ? list->find(args[1]) : nullptr;
    const Artifact model = artifact_from(bot ? bot->find("model") : nullptr, "model");
    const std::string path = model.local_dir.empty() ? model.path : local_gguf(model.local_dir);
    if (path.empty()) return 78;
    std::cout << path << "\n";
    return 0;
  }
  if (!args.empty()) return usage();

  std::map<std::string, Bot> bots;
  if (list && list->isObj())
    for (auto &kv : *list->obj) {
      Bot b;
      b.id = kv.first;
      b.unit = "mag-model@" + b.id + ".service";
      auto num = [&](const char *k) { auto p = kv.second.find(k); return p ? (int)p->asNum() : 0; };
      b.label = kv.second.find("label") ? kv.second.find("label")->asStr() : b.id;
      b.thinking_control = kv.second.find("thinking_control") ? kv.second.find("thinking_control")->asStr() : "none";
      if (b.thinking_control != "toggle" && b.thinking_control != "effort") b.thinking_control = "none";
      if (auto gpu = kv.second.find("gpu"); gpu && gpu->asStr() == "mi50")
        b.gpu_runtime = runtime && runtime->find("dir") ? runtime->find("dir")->asStr() : "";
      if (!b.gpu_runtime.empty()) {
        const auto *variant = kv.second.find("gpu_runtime_variant");
        b.gpu_variant = variant ? variant->asStr() : "upstream";
        if (b.gpu_variant == "gfx906-dev-v2") {
          const Val *exp = kv.second.find("gfx906_experiment");
          const Val *tiles = exp ? exp->find("tiles_64") : nullptr;
          b.gpu_runtime += tiles && tiles->asBool() ? "/19378433bbd8a90c014d691383203f304a3377f8" : "/36e84ddb7e5792af6994ee79e12452ba4c918e63";
          b.gpu_runtime += "/hip-gfx906-dev-v2/bin/llama-server";
        }
        else if (b.gpu_variant == "upstream")
          b.gpu_runtime += "/" + rev + "/hip-gfx906/bin/llama-server";
        else if (b.gpu_variant == "maya-glm53") {
          const Val *maya = kv.second.find("maya");
          const Val *dir = maya ? maya->find("runtime") : nullptr;
          b.gpu_runtime = dir && !dir->asStr().empty() ? dir->asStr() + "/build/maya" : "/nonexistent/maya";
          if (const Val *hw = kv.second.find("hardware_profiles"); hw && hw->isObj())
            b.hardware_profiles = *hw;
        }
        else {
          std::cerr << "mag-modeld: unknown GPU runtime variant for " << b.id << "\n";
          return 78;
        }
      }
      b.port = num("port");
      b.numa = num("numa");
      b.ctx = num("ctx");
      b.model = artifact_from(kv.second.find("model"), "model");
      b.draft = artifact_from(kv.second.find("draft"), "draft");
      b.mmproj = artifact_from(kv.second.find("mmproj"), "mmproj");
      b.base_spec_hash = spec_hash(kv.second);
      b.spec_hash = b.base_spec_hash;
      if (b.gpu_variant == "maya-glm53")
        configure_hardware(b, selected_hardware(kv.second, b.id));
      if (!b.model.configured || b.port <= 0) {
        std::cerr << "mag-modeld: bot " << b.id << " lacks model.path/port\n";
        return 78;
      }
      bots.emplace(b.id, std::move(b));
    }
  if (bots.empty()) { std::cerr << "mag-modeld: no bots configured\n"; return 78; }

  signal(SIGPIPE, SIG_IGN);
  struct sigaction sa{};
  sa.sa_handler = [](int) { g_stop = true; };
  sigaction(SIGTERM, &sa, nullptr);
  sigaction(SIGINT, &sa, nullptr);
  curl_global_init(CURL_GLOBAL_DEFAULT);
  mkdir(g_run_dir.c_str(), 0755);
  std::map<std::string, std::string> last;
  logf("mag-modeld: " + std::to_string(bots.size()) + " bots from " + config);
  time_t pruned = 0;
  auto next_orphan_recovery = Clock::time_point::min();
  while (!g_stop) {
    if (time(nullptr) - pruned > 3600) {
      pruned = time(nullptr);
      for (auto &kv : bots) prune_prefix_files(kv.first);
    }
    read_control(bots);
    for (auto &kv : bots) {
      // A broken boot recovery must never block the other CPU bots or
      // launch the interrupted Qwen candidate. Recovery is scoped to Qwen.
      if (kv.first == "qwen" && recovery_blocked()) {
        const auto active = unit_state(kv.second.unit).active;
        if (active == "active" || active == "activating" || active == "reloading") systemctl("stop", kv.second.unit);
        kv.second.state = "failed";
        kv.second.detail = "Maya-Recovery erforderlich; Qwen bleibt aus";
        if (orphaned_qualification() && Clock::now() >= next_orphan_recovery) {
          // No synchronous recovery in the supervisor's polling loop.
          // A still-running configuration helper may own install.lock;
          // the bounded service retries on the next interval in that case.
          systemctl("start", "mag-maya-orphan-recovery.service");
          next_orphan_recovery = Clock::now() + std::chrono::seconds(30);
        }
        continue;
      }
      step(kv.second);
      if (kv.second.state != kv.second.state_seen) {
        kv.second.state_seen = kv.second.state;
        kv.second.state_since = time(nullptr);
      }
      const std::string now = kv.second.state + (kv.second.detail.empty() ? "" : " (" + kv.second.detail + ")");
      if (last[kv.first] != now) logf(kv.first + ": " + now);
      last[kv.first] = now;
    }
    write_status(bots);
    for (int i = 0; i < poll_ms / 100 && !g_stop; i++) usleep(100 * 1000);
  }
  return 0;
}
