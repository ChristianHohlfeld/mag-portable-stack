#pragma once
// What must not reach the chat from a model's answer: an answer that is only
// a name, and the speaker head of the prompt copied into the answer.
// Pure, CPU-free helpers shared with tests/test_reply_filter.cpp.
#include <algorithm>
#include <cctype>
#include <string>
#include <utility>
#include <vector>

namespace reply {

inline std::string lower(std::string s) {
  for (char &c : s) c = static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
  return s;
}

// Without wrapping brackets, markup and punctuation: "[Nemotron]", "**Chris:**".
inline std::string bare_token(const std::string &s) {
  static const char *junk = " \r\n\t*_`\"'.!?:;,@[](){}<>-";
  const auto x = s.find_first_not_of(junk);
  if (x == std::string::npos) return "";
  const auto y = s.find_last_not_of(junk);
  return s.substr(x, y - x + 1);
}

// A reply that is only a participant name ("Nemotron", "[Nemotron]", "**Chris:**"):
// the model echoed a transcript label and stopped. Never real content.
inline bool name_only(const std::string &text, const std::vector<std::string> &names) {
  std::string core;
  for (unsigned char c : text)
    if (!std::isspace(c) && c != '[' && c != ']' && c != '(' && c != ')' &&
        c != '*' && c != '_' && c != '`' && c != '"' && c != '\'' && c != ':' &&
        c != '.' && c != '!' && c != '@' && c != ',' && c != '-')
      core.push_back(static_cast<char>(std::tolower(c)));
  if (core.empty()) return false; // empty = interrupted turn, handled elsewhere
  for (const auto &n : names) {
    std::string nn;
    for (unsigned char c : n)
      if (!std::isspace(c) && c != '[' && c != ']' && c != '(' && c != ')' &&
          c != '*' && c != '_' && c != '`' && c != '"' && c != '\'' && c != ':' &&
          c != '.' && c != '!' && c != '@' && c != ',' && c != '-')
        nn.push_back(static_cast<char>(std::tolower(c)));
    if (!nn.empty() && core == nn) return true;
  }
  return false;
}

// The room names who spoke in the prompt with "[Sprecher <Name>] ", a
// message of Chris with its clock in front ("(Mi 18.11. 14:10)\n"). A model
// copies that head into its own answer; at the start of an answer it is
// taken out, once or as often as it was copied. Nothing else is touched.
inline size_t clock_label_end(const std::string &t, size_t at) {
  // "(Mi 18.11. 14:10)": two letters, day, month, hour and minute.
  static const char shape[] = "(aa 00.00. 00:00)";
  if (t.size() < at + sizeof shape - 1) return std::string::npos;
  for (size_t i = 0; i + 1 < sizeof shape; ++i) {
    const unsigned char c = (unsigned char)t[at + i], s = (unsigned char)shape[i];
    if (s == 'a' ? !std::isalpha(c) : s == '0' ? !std::isdigit(c) : c != s) return std::string::npos;
  }
  return at + sizeof shape - 1;
}
inline size_t speaker_tag_end(const std::string &t, size_t at) {
  static const std::string open = "[Sprecher ";
  if (t.compare(at, open.size(), open) != 0) return std::string::npos;
  const size_t close = t.find(']', at + open.size());
  if (close == std::string::npos || close - at > 72 || t.find('\n', at) < close) return std::string::npos;
  return close + 1;
}
inline std::string strip_speaker_tags(const std::string &text) {
  size_t at = 0;
  for (;;) {
    size_t p = at;
    while (p < text.size() && std::isspace((unsigned char)text[p])) ++p;
    size_t end = clock_label_end(text, p);
    if (end == std::string::npos) end = speaker_tag_end(text, p);
    if (end == std::string::npos) break;
    at = end;
  }
  if (at == 0) return text;
  while (at < text.size() && std::isspace((unsigned char)text[at])) ++at;
  return text.substr(at);
}
// While streaming: could the head still turn out to be such a tag ("[Spre",
// "(Mi 18.1")? Then the bubble waits, so no part of it is ever shown.
inline bool maybe_speaker_tag(const std::string &partial) {
  const std::string t = strip_speaker_tags(partial);
  size_t p = 0;
  while (p < t.size() && std::isspace((unsigned char)t[p])) ++p;
  const std::string head = t.substr(p);
  if (head.empty()) return t.size() != partial.size(); // only tags so far
  static const std::string open = "[Sprecher ", clock = "(aa 00.00. 00:00)";
  if (head.size() < open.size()) {
    if (open.compare(0, head.size(), head) == 0) return true;
  } else if (head.compare(0, open.size(), open) == 0) {
    return head.size() <= 72 && head.find_first_of("]\n") == std::string::npos;
  }
  if (head[0] == '(' && head.size() < clock.size()) {
    for (size_t i = 0; i < head.size(); ++i) {
      const unsigned char c = (unsigned char)head[i], s = (unsigned char)clock[i];
      if (s == 'a' ? !std::isalpha(c) : s == '0' ? !std::isdigit(c) : c != s) return false;
    }
    return true;
  }
  return false;
}

// While streaming: could this still end up as a bare name ("Ne", "[Nemotron",
// "Nemotron (ne")? Then hold the bubble; it may turn out to be silent.
inline bool maybe_name_only(const std::string &partial, const std::vector<std::string> &names) {
  const std::string c = lower(bare_token(partial));
  if (c.empty()) return true;
  for (const auto &n : names) {
    const std::string ln = lower(n);
    if (ln.empty()) continue;
    if (ln.rfind(c, 0) == 0) return true;
    if (c.rfind(ln, 0) == 0) {
      const std::string rest = c.substr(ln.size());
      if (bare_token(rest).empty()) return true;
      const auto r = rest.find_first_not_of(" ");
      if (r != std::string::npos && rest[r] == '(' && rest.size() < 48 &&
          rest.find(')') == std::string::npos) return true;
    }
  }
  return false;
}
} // namespace reply
