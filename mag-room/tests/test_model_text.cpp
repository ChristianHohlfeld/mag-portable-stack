// What a model wrote, made fit for the chat (llm.hpp): raw markup is
// read and never shown, a text that runs in circles is cut to its first
// round, and the arguments of a tool call are a JSON object or marked.
#include <unistd.h>
#include "../native/llm.hpp"
#include "../native/goal.hpp"
#include "../native/state_driver.hpp"
#include <cstdio>
using namespace mag;
using namespace mag::llm;
static int fails = 0;
#define CHECK(x) do { if (!(x)) { std::fprintf(stderr, "FAIL %s:%d %s\n", __FILE__, __LINE__, #x); ++fails; } } while (0)
using Pair = std::pair<std::string, std::string>; // text, thoughts

static Pair clean(const std::vector<std::string> &deltas) {
  Clean c;
  Pair out;
  for (auto &d : deltas) c.feed(d, out.first, out.second);
  c.flush(out.first, out.second);
  return out;
}
// The same text in pieces of every size: a tag may be split anywhere.
static bool any_split(const std::string &raw, const Pair &want) {
  for (size_t size = 1; size <= raw.size(); ++size) {
    std::vector<std::string> deltas;
    for (size_t at = 0; at < raw.size(); at += size) deltas.push_back(raw.substr(at, size));
    if (clean(deltas) != want) { std::fprintf(stderr, "  pieces of %zu: \"%s\" | \"%s\"\n", size, clean(deltas).first.c_str(), clean(deltas).second.c_str()); return false; }
  }
  return true;
}
static std::string times(const std::string &s, int n) {
  std::string out;
  for (int i = 0; i < n; ++i) out += s;
  return out;
}

int main() {
  alarm(60);
  // ---- markup --------------------------------------------------------------
  // Nemotron: an empty thought in front of the answer, as its template writes it.
  CHECK(any_split("<think></think>Die neue Szene ist bereit!", {"Die neue Szene ist bereit!", ""}));
  CHECK(any_split("<think>Erst rechnen: 2+2.</think>Vier.", {"Vier.", "Erst rechnen: 2+2."}));
  CHECK(any_split("Fertig.<|im_end|>", {"Fertig.", ""}));
  CHECK(any_split("Ich baue das.<tool_call>\n<function=image_generate>\n<parameter=title>\nX\n</parameter>\n</function>\n</tool_call>", {"Ich baue das.", ""}));
  // A turn the model made up for Chris is not its answer.
  CHECK(any_split("Gern.<|im_end|>\n<|im_start|>user\nUnd jetzt?<|im_end|>\n<|im_start|>assistant\nWeiter.", {"Gern.\n\nWeiter.", ""}));
  // Ordinary text keeps its angle brackets, and code is never markup.
  CHECK(any_split("<b>fett</b>, a < b und <em>x</em> <div>", {"<b>fett</b>, a < b und <em>x</em> <div>", ""}));
  const std::string about = "Das Template beginnt mit `<|im_start|>user`.\n```\n<think>\n<|im_start|>assistant\n```\nSo ist das.";
  CHECK(any_split(about, {about, ""}));
  // The start of a tag that never arrived is no text; a lone bracket is.
  CHECK(clean({"Ende<|im_st"}).first == "Ende");
  CHECK(clean({"a <"}).first == "a <");
  // A plan and an unclosed "<thought" (Lena, a browser task): not text, in any split.
  const std::string plan = "Step 1: Type search term in element 3. Step 2: Press Enter. Step 3: Look at results.";
  const std::string scroll = "Step 1: Scroll down to see more results...";
  CHECK(any_split("Ich schaue nach.\n" + plan + "\nFertig.", {"Ich schaue nach.\nFertig.", ""}));
  CHECK(any_split("Weiter im Blick.\n<thought\n" + scroll, {"Weiter im Blick.\n", "\n" + scroll}));
  CHECK(any_split("Ja.<think>still</think> Nein.", {"Ja. Nein.", "still"}));

  // ---- circles ---------------------------------------------------------------
  const std::string round = "Die neue Szene „Das große Abenteuer“ ist bereit! Ich habe eine längere Abfolge eingebaut. 🦊✨\n";
  const std::string lead = "Hier ist sie: ";
  CHECK(round.size() > 60 && round.size() < 150);
  CHECK(circles(lead + times(round, 3), false) == std::string::npos);   // a sentence said three times may be meant
  CHECK(circles(lead + times(round, 4), false) == (lead + round).size());
  // Noticed in the middle of the next round: still cut to exactly one.
  CHECK(circles(lead + times(round, 4) + "Die neue Sz", false) == (lead + round).size());
  CHECK(circles(lead + times(round, 6) + "Die", false) == (lead + round).size());
  // A long passage three times over is enough.
  const std::string longer = round + "Der Gnom winkt dem Fuchs zu, der Fuchs wedelt mit dem Schwanz, und beide gehen zusammen durch den Schnee.\n";
  CHECK(longer.size() >= 150 && circles(lead + times(longer, 2), false) == std::string::npos && circles(lead + times(longer, 3), false) == (lead + longer).size());
  // Never in the middle of a character, wherever the circle began.
  const std::string odd = "Ĥ" + times("ä und so weiter und so fort, immer und immer wieder dasselbe, ohne Ende. ", 5);
  CHECK(mj::utf8_fix(odd.substr(0, circles(odd, false))) == odd.substr(0, circles(odd, false)));
  // Code and arguments may repeat themselves: a grid of equal cells is no circle ...
  const std::string cell = "  <div class=\"cell\"></div>\n";
  CHECK(circles("<div class=\"grid\">\n" + times(cell, 64), true) == std::string::npos);
  CHECK(circles("```html\n" + times(cell, 64), in_code("```html\n" + times(cell, 64))) == std::string::npos);
  CHECK(in_code("```html\n<p>") && !in_code("```html\n<p>\n```\nFertig."));
  const std::string action = "{\"actor\":\"Fuchs\",\"do\":\"jump\",\"seconds\":1},";
  CHECK(circles("{\"actions\":[" + times(action, 12), true) == std::string::npos);
  // ... until it is far over the top.
  CHECK(circles(times(round, 60), true) == round.size());
  // A short thing said two thousand bytes long is a circle in prose.
  CHECK(circles(times("ha ", 700), false) == 3);
  CHECK(circles("| a | b |\n|---|---|\n" + times("| 1 | 2 |\n", 12), false) == std::string::npos);
  // The same passage a fourth time with something else in between.
  const std::string passage = "Ich habe eine längere Abfolge an Bewegungen eingebaut, damit es etwas lebhafter zugeht, und den Fuchs zweimal springen lassen. ";
  std::string varied;
  for (int i = 1; i <= 4; ++i) varied += "Fassung " + std::to_string(i) + ": " + passage + "\n";
  CHECK(circles(varied, false) != std::string::npos && circles(varied, false) < 2 * passage.size());
  CHECK(circles("Fassung 1: " + passage + "\nFassung 2: " + passage, false) == std::string::npos);

  // ---- arguments of a tool call ------------------------------------------------
  // The call that ran away: behind the arguments the model's markup and its answer in circles.
  ToolCall away;
  away.arguments = "{\"ground\":\"snow\",\"title\":\"Das große Abenteuer von Gnom und Fuchs\"}</tool_call><|im_end|>\\n" +
                   times("<|im_start|>assistant\\nDie neue Szene ist bereit! 🦊|\\n", 40);
  CHECK(find_tag(away.arguments) != std::string::npos);
  mend(away);
  CHECK(away.valid && jstr(jparse(away.arguments), "title") == "Das große Abenteuer von Gnom und Fuchs" && jstr(jparse(away.arguments), "ground") == "snow");
  ToolCall fine;
  fine.arguments = "{\"command\":\"echo \\\"hi\\\"\"}";
  mend(fine);
  CHECK(fine.valid && fine.arguments == "{\"command\":\"echo \\\"hi\\\"\"}");
  ToolCall none;
  mend(none);
  CHECK(none.valid && none.arguments == "{}");
  for (const char *broken : {"{\"fact\":\"abgeschnitten", "[1,2]", "nichts", "{\"a\":1}</tool_call>{\"b\":"}) {
    ToolCall call;
    call.arguments = broken;
    mend(call);
    CHECK(std::string(broken) == "{\"a\":1}</tool_call>{\"b\":" ? call.valid && call.arguments == "{\"a\":1}" : !call.valid && call.arguments == "{}");
  }

  // ---- thoughts --------------------------------------------------------------
  // An outline as the server hands it on (Lena, 2026-11-11): the first
  // line without its indent, the rest indented, groups without headings, and
  // an entry with nothing behind its bullet.
  const std::string outline = "*   Current Status: Lena is back.\n    *   Context: 3D models.\n    *   Goal: answer.\n\n"
                              "    *   The model is simple.\n    *   \n\n\n    *   Be concise.\n";
  CHECK(tidy_thoughts(outline) == "*   Current Status: Lena is back.\n*   Context: 3D models.\n*   Goal: answer.\n\n*   The model is simple.\n\n*   Be concise.");
  CHECK(tidy_thoughts("*   \n*   \n-\n1.\n  2)\n•\n") == "");
  CHECK(tidy_thoughts("\n\n  \n") == "");
  CHECK(tidy_thoughts("Plan:\n- Respond \"ok\".\n") == "Plan:\n- Respond \"ok\".");
  CHECK(tidy_thoughts("Total: 2+2 = 4.\n1. a\n10. b") == "Total: 2+2 = 4.\n1. a\n10. b");
  // What is nested stays nested, and code keeps its shape.
  CHECK(tidy_thoughts("    1.  Steps:\n        *   first\n        *   second\n    ```\n      x = 1\n    ```") ==
        "1.  Steps:\n    *   first\n    *   second\n```\n  x = 1\n```");

  // ---- errors ----------------------------------------------------------------
  const std::string quoted = "Failed to parse tool call arguments as JSON: [json.exception.parse_error.101] parse error at line 1, column 12345: "
                             "syntax error while parsing value - invalid string: missing closing quote; last read: '\"Das große Abenteuer\\\"}</tool_call>\\n" +
                             times("<|im_start|>assistant\\nDie neue Szene ist bereit!|\\n", 40) + "'";
  CHECK(short_error(quoted) == "Ein Werkzeugaufruf im Verlauf war nicht lesbar; der Modell-Server hat die Anfrage abgelehnt.");
  const std::string other = short_error("Something broke:\\nline two\n<|im_start|>assistant\\n" + times("und so weiter ", 100));
  CHECK(other == "Something broke: line two");
  CHECK(short_error(times("ä", 400)).size() <= 244 && find_tag(short_error(times("x<|im_end|>", 9))) == std::string::npos);

  // A raw tool call in the thoughts is one real call; the chat text stays clean.
  {
    const Val tools = jparse(R"([{"type":"function","function":{"name":"browser_click","parameters":{"type":"object","properties":{"n":{"type":"integer"}}}}},
      {"type":"function","function":{"name":"browser_type","parameters":{"type":"object","properties":{"text":{"type":"string"},"n":{"type":"integer"}}}}}])");
    auto call = [](const std::string &name, const std::string &params) { return "<tool_call>\n<function=" + name + ">\n" + params + "</function>\n</tool_call>"; };
    const std::string raw = call("browser_click", "<parameter=n>\n28\n</parameter>\n");
    Clean c;
    std::string text, thought;
    c.feed(raw, text, thought);
    c.flush(text, thought);
    CHECK(text.empty() && thought.empty());
    const goal::Rescue got = goal::rescue(raw, tools);
    CHECK(got.markup && got.calls.size() == 1 && got.calls[0].name == "browser_click");
    CHECK(jnum(jparse(got.calls[0].arguments), "n") == 28);
    // What the schema calls a string stays one, whatever it looks like.
    const goal::Rescue typed = goal::rescue(call("browser_type", "<parameter=text>\n2024\n</parameter>\n<parameter=n>\n1\n</parameter>\n"), tools);
    CHECK(typed.calls.size() == 1 && jstr(jparse(typed.calls[0].arguments), "text") == "2024" && jnum(jparse(typed.calls[0].arguments), "n") == 1);
    std::string why;
    CHECK(goal::args_ok(tools, typed.calls[0], why));
    const goal::Rescue two = goal::rescue(raw + call("browser_click", "<parameter=n>\n2\n</parameter>\n"), tools);
    CHECK(two.calls.size() == 2);
    const goal::Rescue cut = goal::rescue("<tool_call>\n<function=browser_click>\n<parameter=n>\n28", tools);
    CHECK(cut.markup && cut.calls.empty());
    CHECK(!goal::rescue("Ich klicke auf Element 28.", tools).markup);
  }
  // Status questions are not a new task; a shop request and a correction are.
  {
    CHECK(goal::classify("Done?") == goal::Kind::Status);
    CHECK(goal::classify("Und?") == goal::Kind::Status);
    CHECK(goal::classify("Hallo") == goal::Kind::Status);
    CHECK(goal::classify("Nenne fuer mich zwei Schrumpfschlauch transparent auf Amazon.de 18650") == goal::Kind::Task);
    CHECK(goal::classify("Nicht 2 Stueck sondern 2s") == goal::Kind::Correction);
    CHECK(goal::needs_items("Schrumpfschlauch auf Amazon.de"));
  }
  // Compact keeps the goal, the correction and the latest page, and drops an older page dump.
  {
    Val msgs = Val::array();
    Val sys = Val::object();
    sys["role"] = "system";
    sys["content"] = "system";
    msgs.push(sys);
    Val user = Val::object();
    user["role"] = "user";
    user["content"] = "Chris: @Lena Nenne fuer mich zwei Schrumpfschlauch transparent auf Amazon.de";
    msgs.push(user);
    auto dump = [](const std::string &marker) {
      Val a = Val::object(), t = Val::object();
      a["role"] = "assistant";
      a["content"] = "";
      a["tool_calls"] = Val::array();
      t["role"] = "tool";
      t["content"] = "Seite-Version: 1\nURL: https://www.amazon.de/s?k=schlauch\nElemente\n" + marker + std::string(3000, 'x');
      return std::pair<Val, Val>{a, t};
    };
    for (const char *m : {"OLDDUMPzzzz", "MIDPAGE", "LASTPAGEZZ"}) {
      auto p = dump(m);
      msgs.push(p.first);
      msgs.push(p.second);
    }
    Val fix = Val::object();
    fix["role"] = "user";
    fix["content"] = "Nicht 2 Stueck sondern 2s";
    msgs.push(fix);
    Val goal = Val::object();
    goal::begin(goal, "lena", "Nenne fuer mich zwei Schrumpfschlauch transparent auf Amazon.de");
    goal::correct(goal, "Nicht 2 Stueck sondern 2s");
    CHECK(goal::shrink(msgs, goal, 400) > 0);
    const std::string flat = mj::dump(msgs);
    CHECK(flat.find("Schrumpfschlauch") != std::string::npos);
    CHECK(flat.find("Nicht 2 Stueck sondern 2s") != std::string::npos);
    CHECK(flat.find("LASTPAGEZZ") != std::string::npos);
    CHECK(flat.find("OLDDUMPzzzz") == std::string::npos);
  }

  // Directional controller: observations, cycles, migration and persistence.
  {
    Val d = Val::object(), file = Val::object();
    state_driver::orient(d, "aim", "Improve code", "Tests and real behavior");
    file["kind"] = "write_verified";
    file["path"] = "/home/bot/code.cpp";
    file["sha256"] = "hash-A";
    file["bytes"] = 10;
    auto a = state_driver::observe(d, "write_file", "write-A", file, Val(), true, "", 8);
    CHECK(a.novel && a.changed && !a.yield);
    file["kind"] = "read_verified";
    auto b = state_driver::observe(d, "read_file", "read-A", file, Val(), true, "", 8);
    CHECK(!b.novel && !b.changed && b.stagnant == 1);
    file["sha256"] = "hash-B";
    CHECK(state_driver::observe(d, "read_file", "read-A", file, Val(), true, "", 8).novel);
    file["sha256"] = "hash-A";
    auto c = state_driver::observe(d, "read_file", "read-A", file, Val(), true, "", 8);
    CHECK(c.revisit && !c.novel && c.changed);
    d = jparse(mj::dump(d));
    CHECK(jnum(d, "revision") == 4);
    for (int i = 0; i < 6; ++i)
      CHECK(!state_driver::observe(d, "read_file", "read-A", file, Val(), true, "", 8).yield);
    CHECK(state_driver::observe(d, "read_file", "read-A", file, Val(), true, "", 8).yield);
    CHECK(jstr(d, "aim") == "Improve code" && jnum(d, "strategy") == 1);
    state_driver::orient(d, "revised", "Improve usability", "Fewer defects");
    CHECK(d["facts"].isObj() && d["facts"].size() == 1 && d["history"].size() == 0);
  }
  {
    Val d = Val::object();
    state_driver::orient(d, "browser", "Find result", "Evidence");
    Val page = jparse(R"({"url":"https://example.org","elements":[{"n":1,"label":"Item","kind":"link","x":1}]})");
    CHECK(state_driver::observe(d, "browser_look", "look", Val(), page, true, "", 8).novel);
    page["elements"].arr->front()["n"] = 27;
    page["elements"].arr->front()["x"] = 50;
    CHECK(!state_driver::observe(d, "browser_look", "look", Val(), page, true, "", 8).novel);
    page["elements"].arr->front()["label"] = "Another item";
    CHECK(state_driver::observe(d, "browser_click", "click", Val(), page, false, "stale element", 8).novel);
    CHECK(!state_driver::observe(d, "browser_click", "click2", Val(), Val(), false, "unconfirmed", 8).novel);
  }

  // The context budget of a prompt (llm.hpp, prompt size).
  {
    CHECK(active_prompt_limit(17412, 65536, true) == 49152);
    CHECK(active_prompt_limit(17412, 65536, false) == 24576);
    CHECK(active_prompt_limit(17412, 0, true) == 17412);
    CHECK(active_prompt_limit(17412, 16384, false) == 8192);
    CHECK(context_budget(49152, 65536) == 49152);           // room_ctx 49152, ctx 65536
    CHECK(context_budget(60000, 65536) == 65536 - 16384);   // never into the answer and the reserve
    CHECK(context_budget(16000, 16384) == 8192);             // a small server keeps half for the prompt
    CHECK(context_budget(16000, 0) == 16000);                // ctx unknown: the room's limit
    CHECK(compact_target(49152) == 40960);
    CHECK(compact_target(16000) == 13333);
    CHECK(answer_tokens(4096, 65536, 40000) == 4096);
    CHECK(answer_tokens(20000, 65536, 40000) == 8192);       // an answer writes at most 8192
    CHECK(answer_tokens(8192, 65536, 60000) == 5536);        // and no more than the context leaves
    CHECK(answer_tokens(8192, 0, 60000) == 8192);
    CHECK(server_ctx_from_error("request (16497 tokens) exceeds the available context size (16384 tokens), try increasing it") == 16384);
    CHECK(server_ctx_from_error("the context size (abc) is odd") == 0);
    CHECK(server_ctx_from_error("Modell nicht erreichbar") == 0);
  }
  {
    // Pictures count by their size (one token per 28x28 px, at least 280), not by their base64.
    std::string png("\x89PNG\r\n\x1a\n\0\0\0\rIHDR\0\0\x05\0\0\0\x03\x20", 24); // 1280 x 800
    long w = 0, h = 0;
    CHECK(image_size(png, w, h) && w == 1280 && h == 800);
    std::string jpeg("\xFF\xD8\xFF\xE0\0\x04" "ab\xFF\xC0\0\x11\x08\x02\xD0\x05\x00", 18); // APP0, then SOF0 720 x 1280
    CHECK(image_size(jpeg, w, h) && w == 1280 && h == 720);
    CHECK(!image_size("not an image", w, h));
    CHECK(image_tokens_of("data:image/png;base64," + b64_encode(png)) == 46 * 29);
    CHECK(image_tokens_of("data:image/jpeg;base64,AAAA") == 1024);  // unknown size
    Val body = jparse(R"({"messages":[{"role":"system","content":"S"},{"role":"user","content":[
      {"type":"text","text":"Bild:"},{"type":"image_url","image_url":{"url":"data:image/png;base64,)" + b64_encode(png) + R"("}}]}],
      "tools":[{"type":"function","function":{"name":"shell"}}],"max_tokens":4096})");
    PromptSize size;
    Val req = template_request(body, size);
    CHECK(size.images == 1 && size.image_tokens == 46 * 29);
    CHECK(mj::dump(req).find("base64") == std::string::npos && req.find("tools") && !req.find("max_tokens"));
    CHECK((*req["messages"].arr)[1]["content"].asArr().size() == 1);
    // The estimate is the JSON without pictures, with a margin, plus the pictures.
    const long estimate = estimate_prompt_tokens(body);
    CHECK(estimate > (long)mj::dump(req).size() / 3 + 46 * 29 && estimate < (long)mj::dump(req).size() / 2 + 46 * 29);
    // A server that does not answer: the estimate stands, and why.
    Backend gone;
    gone.port = 1;
    const PromptSize fallback = prompt_size(gone, body, 2);
    CHECK(!fallback.exact && fallback.tokens == estimate && !fallback.error.empty());
  }
  {
    // A long tool result keeps its head and its end; the middle is named.
    Val tool = Val::object();
    tool["role"] = "tool";
    tool["tool_call_id"] = "call_1";
    std::string out = "ANFANG ";
    for (int i = 0; i < 4000; ++i) out += "Zeile äöü ";
    out += " ENDE";
    tool["content"] = out;
    CHECK(clip_tool_result(tool, 3000));
    const std::string cut = jstr(tool, "content");
    CHECK(cut.size() <= 3000 && cut.rfind("ANFANG", 0) == 0 && cut.find("ENDE") != std::string::npos);
    CHECK(cut.find("Zeichen dieses Werkzeugergebnisses ausgelassen") != std::string::npos);
    CHECK(mj::utf8_valid(cut) && jstr(tool, "tool_call_id") == "call_1");
    CHECK(!clip_tool_result(tool, 3000));
    std::string edge(1025, 'x');
    CHECK(clip_middle(edge, 1024) && edge.size() <= 1024);
    CHECK(!clip_middle(edge, 1024));
    CHECK(!clip_tool_result(tool, 4000));  // already fits
  }

  if (fails) return 1;
  std::printf("model text ok\n");
  return 0;
}
