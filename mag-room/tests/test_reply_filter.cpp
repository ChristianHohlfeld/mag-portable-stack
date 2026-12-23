#include <unistd.h>
#include "../native/reply_filter.hpp"
#include <cstdio>
#include <cstdlib>
using namespace reply;
static int fails = 0;
#define CHECK(x) do { if (!(x)) { std::fprintf(stderr, "FAIL %s:%d %s\n", __FILE__, __LINE__, #x); ++fails; } } while (0)
int main() {
  alarm(60);
  CHECK(is_pass("PASS"));
  CHECK(is_pass("  pass.\n"));
  CHECK(is_pass("**PASS**"));
  CHECK(leading_pass("PASS\n\n- User: [Chris]: Hallo?"));
  CHECK(!leading_pass("PASS"));
  CHECK(maybe_pass("PASS\n\n- User: x"));
  CHECK(!leading_pass("Passwort ist falsch\nmehr"));
  CHECK(!leading_pass("Hier ist der Code:\nPASS"));
  CHECK(is_pass("[Gemma] PASS"));
  CHECK(is_pass("**[PASS]**"));
  CHECK(is_pass("<PASS>"));
  CHECK(!is_pass("Passend dazu: X"));
  CHECK(is_pass("Kein Content")); // live 2026-11-07, a bot chipping in
  CHECK(is_pass("*kein content.*"));
  CHECK(is_pass("No content"));
  CHECK(!is_pass("Kein Content-Problem, nur ein Layoutfehler"));
  CHECK(!is_pass("Keine Antwort."));
  CHECK(maybe_pass("Kein Con"));
  CHECK(maybe_pass("Kein Content."));
  CHECK(!maybe_pass("Kein Problem"));
  CHECK(is_pass("[[MAG:ENDE]]")); // live 2026-11-07
  CHECK(is_pass(" [[MAG:WEITER]]\n"));
  CHECK(!is_pass("Fertig. [[MAG:ENDE]]"));
  CHECK(maybe_name_only("Ge", {"Chris", "Gemma"}));
  CHECK(maybe_name_only("[Gemma", {"Chris", "Gemma"}));
  CHECK(maybe_name_only("Gemma (gpt-o", {"Chris", "Gemma"}));
  CHECK(!maybe_name_only("Gemma hat", {"Chris", "Gemma"}));
  CHECK(is_pass("[PASS]"));
  CHECK(is_pass(" [pass]\n"));
  CHECK(is_pass("[Chris] [PASS]"));
  CHECK(name_only("Gemma", {"Gemma", "Chris"}));
  CHECK(name_only("[Gemma]:", {"Gemma", "Chris"}));
  CHECK(name_only("**Chris**", {"Gemma", "Chris"}));
  CHECK(!name_only("Gemma, schau mal hier", {"Gemma", "Chris"}));
  CHECK(!name_only("", {"Gemma"}));
  CHECK(norm_reply("Hallo,  Welt!") == norm_reply("hallo welt"));
  CHECK(!is_pass("Passt so, aber ergänze X"));
  CHECK(maybe_pass("PA"));
  CHECK(maybe_pass("[Ge"));
  CHECK(!maybe_pass("Passt"));
  CHECK(!maybe_pass("Ergänzung: "));
  // The room's speaker head, copied by a model, is taken out at the start only.
  CHECK(strip_speaker_tags("[Sprecher Gemma] Hallo Chris.") == "Hallo Chris.");
  CHECK(strip_speaker_tags("(Mi 18.11. 14:10)\n[Sprecher Gemma] [Sprecher Gemma] Hallo") == "Hallo");
  CHECK(strip_speaker_tags("Hallo [Sprecher Gemma] da") == "Hallo [Sprecher Gemma] da");
  CHECK(strip_speaker_tags("  Nichts davon.") == "  Nichts davon.");
  CHECK(maybe_speaker_tag("[Spre") && maybe_speaker_tag("[Sprecher Gem") && maybe_speaker_tag("(Mi 18.1"));
  CHECK(maybe_speaker_tag("[Sprecher Gemma] ") && !maybe_speaker_tag("[Sprecher Gemma] Hallo"));
  CHECK(!maybe_speaker_tag("(ja) gut") && !maybe_speaker_tag("Hallo"));
  if (fails) return 1;
  std::puts("test-reply-filter ok");
  return 0;
}
