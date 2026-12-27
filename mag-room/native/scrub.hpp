// The keys a VM holds (its site, its Git account, its browser) have no place in
// a chat, a prompt log or the audit log. Known values are taken out of what a
// tool returns before anybody gets it: exact ones, never by their look, because
// a checksum looks the same. A key the bot changes in form (base64) is not
// found; this keeps logs clean, it is no wall around the VM.
#pragma once
#include "util.hpp"

namespace mag {

struct Scrub {
  std::vector<std::string> keys;

  std::string all(std::string text) const {
    for (auto &key : keys) replace_all(text, key, "[Schlüssel]");
    return text;
  }
  // Output as it comes. An end that could be the beginning of a key waits for
  // the next piece; `last` gives out what is left.
  std::string feed(const std::string &piece, bool last = false) {
    held_ = all(held_ + piece);
    size_t keep = 0;
    if (!last)
      for (auto &key : keys)
        for (size_t n = std::min(key.size() - 1, held_.size()); n > keep; --n)
          if (held_.compare(held_.size() - n, n, key, 0, n) == 0) { keep = n; break; }
    const std::string out = held_.substr(0, held_.size() - keep);
    held_.erase(0, held_.size() - keep);
    return out;
  }

private:
  std::string held_;
};

} // namespace mag
