// Per-VM interactive terminal. The browser daemon runs as the guest 'bot'
// user. No host shell or HTTP command endpoint is used.
#pragma once
#include <cerrno>
#include <csignal>
#include <cstdint>
#include <fcntl.h>
#include <pty.h>
#include <stdexcept>
#include <string>
#include <vector>
#include <sys/ioctl.h>
#include <sys/wait.h>
#include <termios.h>
#include <unistd.h>

class GuestPTY {
  int master_ = -1;
  pid_t child_ = -1;
  std::string unsent_;            // keys the terminal did not take yet
  std::vector<pid_t> ended_;      // shells hung up on, not yet collected

  void collect() {
    for (size_t i = 0; i < ended_.size();)
      if (waitpid(ended_[i], nullptr, WNOHANG) != 0) ended_.erase(ended_.begin() + (long)i);
      else ++i;
  }
  void flush() {
    while (master_ >= 0 && !unsent_.empty()) {
      const ssize_t n = ::write(master_, unsent_.data(), unsent_.size());
      if (n > 0) unsent_.erase(0, (size_t)n);
      else if (n < 0 && errno == EINTR) continue;
      else break; // full: the rest goes with the next round of the daemon's loop
    }
  }

public:
  GuestPTY() = default;
  GuestPTY(const GuestPTY &) = delete;
  GuestPTY &operator=(const GuestPTY &) = delete;
  ~GuestPTY() { stop(); }
  int fd() const { return master_; }

  void start(unsigned cols = 85, unsigned rows = 20) {
    if (master_ >= 0) return;
    struct winsize ws{};
    ws.ws_col = static_cast<unsigned short>(cols);
    ws.ws_row = static_cast<unsigned short>(rows);
    child_ = forkpty(&master_, nullptr, nullptr, &ws);
    if (child_ < 0) {
      master_ = -1;
      throw std::runtime_error("forkpty failed");
    }
    if (child_ == 0) {
      setenv("TERM", "xterm-256color", 1);
      setenv("COLORTERM", "truecolor", 1);
      if (getenv("HOME") && chdir(getenv("HOME")) != 0) {} // stays where it is
      char bash[] = "/bin/bash";
      char interactive[] = "-i";
      char *args[]{bash, interactive, nullptr};
      execv(bash, args);
      _exit(127);
    }
    int flags = fcntl(master_, F_GETFL, 0);
    if (flags >= 0) fcntl(master_, F_SETFL, flags | O_NONBLOCK);
  }

  void input(const std::string &data) {
    if (master_ < 0 || data.empty() || data.size() > 600) return;
    // Never wait here: the daemon's CDP loop stays responsive if a command
    // floods the TTY. A paste larger than the TTY's buffer goes in pieces.
    if (unsent_.size() + data.size() > 65536) return;
    unsent_ += data;
    flush();
  }

  void resize(unsigned cols, unsigned rows) {
    if (cols < 20 || cols > 300 || rows < 5 || rows > 120) return;
    if (master_ < 0) start(cols, rows);
    struct winsize ws{};
    ws.ws_col = static_cast<unsigned short>(cols);
    ws.ws_row = static_cast<unsigned short>(rows);
    ioctl(master_, TIOCSWINSZ, &ws);
    if (child_ > 0) kill(child_, SIGWINCH);
  }

  // A viewer attached to a running session: make the foreground program
  // (bash at its prompt, vim, top, ...) repaint its current screen live.
  void redraw() {
    if (master_ < 0) return;
    const pid_t group = tcgetpgrp(master_);
    if (group > 0) kill(-group, SIGWINCH);
    else if (child_ > 0) kill(child_, SIGWINCH);
  }

  std::string output() {
    collect();
    if (master_ < 0) return "";
    flush();
    char data[512];
    ssize_t n = ::read(master_, data, sizeof(data));
    if (n > 0) return std::string(data, static_cast<size_t>(n));
    if (n == 0 || (n < 0 && errno != EAGAIN && errno != EINTR)) {
      stop();
      return "\r\n[Terminal-Sitzung beendet]\r\n";
    }
    return "";
  }

  void stop() {
    if (master_ >= 0) { close(master_); master_ = -1; }
    if (child_ > 0) {
      kill(child_, SIGHUP);
      // Do not block the browser controller waiting for a child process.
      ended_.push_back(child_);
      child_ = -1;
    }
    unsent_.clear();
    collect();
  }
};
