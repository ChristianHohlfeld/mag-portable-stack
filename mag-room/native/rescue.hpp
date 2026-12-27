// A tool call the model wrote as raw markup instead of making it: read here,
// checked against the tool's own schema, and only then a call.
#pragma once
#include "llm.hpp"

#include <algorithm>
#include <cmath>

namespace mag {

// The model writes a call as
//   <tool_call>
//   <function=browser_click>
//   <parameter=n>
//   28
//   </parameter>
//   </function>
//   </tool_call>
// and the server reads it. Where the server's parser gave up it arrives raw in
// the answer: the cleaner drops it, and this reads it. One shown as code (in a
// fence or in backticks) is an example, not a call.
// A value is a string where the tool's schema says string; elsewhere it is
// what its JSON says (a number, true, a list), and a string when it is none.
struct Rescue {
  std::vector<llm::ToolCall> calls;
  bool markup = false;
};

inline void push_call(Rescue &r, const std::string &name, const std::string &args) {
  if (name.empty() || args.empty()) return;
  for (auto &c : r.calls)
    if (c.name == name && c.arguments == args) return; // the same call twice in one chunk
  llm::ToolCall call;
  call.id = "call_rescue_" + random_hex(3);
  call.name = name;
  call.arguments = args;
  call.valid = true;
  r.calls.push_back(call);
}

// Does what follows `before` stand in a code fence or in backticks?
inline bool quoted(const std::string &before) {
  if (llm::in_code(before)) return true;
  const size_t line = before.rfind('\n') == std::string::npos ? 0 : before.rfind('\n') + 1;
  return std::count(before.begin() + (long)line, before.end(), '`') % 2 == 1;
}

inline Rescue rescue(const std::string &raw, const Val &tools) {
  Rescue r;
  static const std::string fn_open = "<function=", fn_close = "</function>", par_open = "<parameter=", par_close = "</parameter>";
  const size_t npos = std::string::npos;
  r.markup = raw.find("<tool_call>") != npos || raw.find(fn_open) != npos;
  for (size_t p = raw.find(fn_open); p != npos; p = raw.find(fn_open, p + 1)) {
    const size_t name_end = raw.find('>', p), end = raw.find(fn_close, p);
    if (name_end == npos || end == npos || name_end > end) continue; // incomplete: not a call
    if (quoted(raw.substr(0, p))) continue;
    const std::string name = trim(raw.substr(p + fn_open.size(), name_end - p - fn_open.size()));
    const Val *props = nullptr;
    if (tools.isArr())
      for (auto &def : tools.asArr())
        if (const Val *fn = def.find("function"); fn && jstr(*fn, "name") == name)
          if (const Val *params = fn->find("parameters")) props = params->find("properties");
    Val args = Val::object();
    bool whole = true;
    for (size_t q = raw.find(par_open, name_end); q != npos && q < end; q = raw.find(par_open, q + 1)) {
      const size_t key_end = raw.find('>', q), value_end = raw.find(par_close, q);
      if (key_end == npos || value_end == npos || key_end > value_end || value_end > end) { whole = false; break; }
      const std::string key = trim(raw.substr(q + par_open.size(), key_end - q - par_open.size()));
      if (key.empty()) { whole = false; break; }
      // The template gives every value lines of its own.
      std::string value = raw.substr(key_end + 1, value_end - key_end - 1);
      if (!value.empty() && value.front() == '\n') value.erase(0, 1);
      if (!value.empty() && value.back() == '\n') value.pop_back();
      const Val *spec = props && props->isObj() ? props->find(key) : nullptr;
      const Val parsed = spec && jstr(*spec, "type") == "string" ? Val() : jparse(value);
      if (parsed.type == Val::NUM || parsed.type == Val::BOOL || parsed.isObj() || parsed.isArr()) args[key] = parsed;
      else args[key] = value;
      q = value_end;
    }
    if (whole) push_call(r, name, mj::dump(args));
  }
  return r;
}

inline bool type_ok(const std::string &want, const Val &v) {
  if (want == "string") return v.type == Val::STR;
  if (want == "boolean") return v.type == Val::BOOL;
  if (want == "integer") return v.type == Val::NUM && std::isfinite(v.num) && v.num == std::floor(v.num);
  if (want == "number") return v.type == Val::NUM && std::isfinite(v.num);
  if (want == "object") return v.isObj();
  if (want == "array") return v.isArr();
  return true;
}

// The call names an offered tool and its arguments match that tool's schema.
inline bool args_ok(const Val &tools, const llm::ToolCall &call, std::string &why) {
  const Val args = jparse(call.arguments);
  if (!args.isObj()) { why = "Argumente sind kein Objekt"; return false; }
  const Val *params = nullptr;
  bool offered = false;
  for (auto &def : tools.asArr()) {
    const Val *fn = def.find("function");
    if (!fn || jstr(*fn, "name") != call.name) continue;
    offered = true;
    params = fn->find("parameters");
    break;
  }
  if (!offered) { why = "Werkzeug wird nicht angeboten"; return false; }
  if (!params || !params->isObj()) return true;
  if (const Val *req = params->find("required"); req && req->isArr())
    for (auto &k : req->asArr())
      if (!args.find(k.asStr())) { why = "Pflichtfeld fehlt: " + k.asStr(); return false; }
  if (const Val *props = params->find("properties"); props && props->isObj())
    for (auto &kv : *args.obj) {
      const Val *spec = props->find(kv.first);
      if (!spec || !spec->isObj()) continue;
      const std::string typ = jstr(*spec, "type");
      if (!typ.empty() && !type_ok(typ, kv.second)) { why = kv.first + " hat den falschen Typ"; return false; }
      if (const Val *en = spec->find("enum"); en && en->isArr() && typ == "string") {
        bool hit = false;
        for (auto &x : en->asArr()) hit = hit || x.asStr() == kv.second.asStr();
        if (!hit) { why = kv.first + " ist keiner der erlaubten Werte"; return false; }
      }
    }
  return true;
}

} // namespace mag
