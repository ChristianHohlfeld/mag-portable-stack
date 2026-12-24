#pragma once
// What must not reach the chat from a model's answer: the bare token PASS
// (the bot's invisible way to leave a turn of its own out), meta lines a
// model writes instead of it, an answer that is only a name, and the
// speaker head of the prompt copied into the answer.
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
inline bool word_char(unsigned char c) { return std::isalnum(c) || c == '_' || c >= 0x80; }

// The bot leaves a turn of its own out: the answer is the bare token PASS.
// Strip wrapping brackets/markup/punctuation: "[PASS]", "(pass)", "<PASS>".
inline std::string bare_token(const std::string &s) {
  static const char *junk = " \r\n\t*_`\"'.!?:;,@[](){}<>-";
  const auto x = s.find_first_not_of(junk);
  if (x == std::string::npos) return "";
  const auto y = s.find_last_not_of(junk);
  return s.substr(x, y - x + 1);
}
// Same words as an earlier line of this chain (case/space/punctuation-blind).
inline std::string norm_reply(const std::string &text) {
  std::string out;
  bool sp = false;
  for (unsigned char c : text) {
    if (std::isalnum(c) || c >= 0x80) { if (sp && !out.empty()) out.push_back(' '); sp = false; out.push_back(static_cast<char>(std::tolower(c))); }
    else sp = true;
  }
  return out;
}
// Meta lines a model writes instead of PASS. Never chat content: live
// 2026-11-06/07 a bot chipped in with "Kein Content" (posted), and the three
// copies in its own wire made it repeat that; another answered with a bare
// room control marker "[[MAG:ENDE]]" (words "mag ende").
inline const std::vector<std::string> &silent_markers() {
  // Only phrases no human answer consists of ("Keine Antwort." can be one).
  static const std::vector<std::string> m = {"kein content", "no content",
                                             "mag ende", "mag weiter"};
  return m;
}
inline bool is_pass(const std::string &text) {
  if (lower(bare_token(text)) == "pass") return true; // **[PASS]**, <pass>, (Pass).
  const std::string words = norm_reply(text);
  for (const auto &m : silent_markers())
    if (words == m) return true; // "Kein Content", "*kein Inhalt.*"
  const auto a = text.find_first_not_of(" \r\n\t*_`\"'.");
  if (a == std::string::npos) return text.find_first_not_of(" \r\n\t") == std::string::npos;
  const auto b = text.find_last_not_of(" \r\n\t*_`\"'.!");
  std::string core = lower(text.substr(a, b - a + 1));
  if (core == "[pass]" || core == "(pass)") return true; // live 21:29: "[PASS]"
  if (core.size() > 2 && core.front() == '[') { // "[Name] PASS"
    const auto c = core.find(']');
    if (c != std::string::npos) core = core.substr(c + 1);
    const auto s = core.find_first_not_of(" ");
    core = s == std::string::npos ? "" : core.substr(s);
  }
  return core == "pass" || core == "(pass)" || core == "[pass]";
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
// "PASS" on its own first line followed by more text: a model on the append-only
// complement wire sometimes continues with an invented transcript
// ("PASS\n\n- User: ..."). The first line decides.
inline bool leading_pass(const std::string &text) {
  const auto a = text.find_first_not_of(" \r\n\t");
  if (a == std::string::npos) return false;
  const auto nl = text.find('\n', a);
  if (nl == std::string::npos) return false;
  return is_pass(text.substr(a, nl - a));
}
// While streaming: could this still turn into PASS? Then do not reveal yet.
inline bool maybe_pass(const std::string &partial) {
  if (leading_pass(partial)) return true; // "PASS\n..." is never shown
  std::string t = lower(partial);
  auto a = t.find_first_not_of(" \r\n\t*_`\"'(");
  if (a == std::string::npos) return true;
  t = t.substr(a);
  if (!t.empty() && t.front() == '[') { // "[Name] PASS"
    const auto c = t.find(']');
    if (c == std::string::npos) return t.size() < 64;
    t = t.substr(c + 1);
    a = t.find_first_not_of(" \r\n\t*_`\"'(");
    if (a == std::string::npos) return true;
    t = t.substr(a);
  }
  if (std::string("pass").rfind(t, 0) == 0) return true; // "p", "pa", ...
  if (t.size() < 32) // "Kein Con" may still become the "Kein Content" marker
    for (const auto &m : silent_markers())
      if (m.rfind(t, 0) == 0 || norm_reply(t) == m) return true;
  return t.rfind("pass", 0) == 0 && t.size() <= 8 &&
         (t.size() == 4 || !word_char((unsigned char)t[4]));
}

} // namespace reply
