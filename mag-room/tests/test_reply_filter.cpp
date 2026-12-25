#include <unistd.h>
#include "../native/reply_filter.hpp"
#include <cstdio>
#include <cstdlib>
using namespace reply;
static int fails = 0;
#define CHECK(x) do { if (!(x)) { std::fprintf(stderr, "FAIL %s:%d %s\n", __FILE__, __LINE__, #x); ++fails; } } while (0)
int main() {
  alarm(60);
  CHECK(maybe_name_only("Ge", {"Chris", "Gemma"}));
  CHECK(maybe_name_only("[Gemma", {"Chris", "Gemma"}));
  CHECK(maybe_name_only("Gemma (gpt-o", {"Chris", "Gemma"}));
  CHECK(!maybe_name_only("Gemma hat", {"Chris", "Gemma"}));
  CHECK(name_only("Gemma", {"Gemma", "Chris"}));
  CHECK(name_only("[Gemma]:", {"Gemma", "Chris"}));
  CHECK(name_only("**Chris**", {"Gemma", "Chris"}));
  CHECK(!name_only("Gemma, schau mal hier", {"Gemma", "Chris"}));
  CHECK(!name_only("", {"Gemma"}));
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
