// The bots' tools: a short, fixed list (stable order, so the prompt prefix
// stays cacheable). Each call returns the text the model reads; what the
// user sees (real command, live output, runtime) is the step in the message.
#pragma once
#include "backup.hpp"
#include "room.hpp"
#include "scene.hpp"
#include "site.hpp"
#include "vm.hpp"

#include <algorithm>
#include <cmath>
#include <regex>
#include <set>

namespace mag::tools {

struct Ctx {
  Room &room;
  vm::Guests &guests;
  Val bot;                 // bot record (id, name, vm, ...)
  std::string message_id;  // the bot message this call belongs to
  const Cancel *cancel = nullptr;
  bool web = true;         // room setting: internet tools allowed
  std::function<void(const std::string &)> output;       // live output of the step
  std::function<void(const Val &)> attach;               // add a file to the bot message
  std::function<void(const Val &)> page;                 // show a published page in the bot message
  Scenes *scenes = nullptr;                              // 3D scenes from the models in the chat
  // A picture from words (the Idol worker's FLUX.2 klein): (prompt, width, height, by, error) -> message id.
  std::function<std::string(const std::string &, int, int, const std::string &, std::string &, const std::string &)> imagine; // ..., then_video
  // A video with its sound (the Idol worker's HyperFlow H3 Flash): (picture's name or "", prompt, by, error, seconds, use) -> message id.
  std::function<std::string(const std::string &, const std::string &, const std::string &, std::string &, int, const std::string &)> film; // picture, prompt, by, error, seconds, use
  // An H3 video of the chat goes on (Idol::extend): (video's name or "", prompt, by, error, seconds) -> message id.
  std::function<std::string(const std::string &, const std::string &, const std::string &, std::string &, int)> extend;
  // A 3D model from a picture of the chat (photo to 3D): (picture's name, quality, error) -> message id.
  std::function<std::string(const std::string &, const std::string &, std::string &)> model;
  size_t asked_at = 0;                                   // parts of the bot message that were there when Chris last wrote
  std::function<void(const std::string &)> shot;         // a picture of the browser (JPEG) for this step
  bool capture_browser_shot = true;                       // step image requested for UI or multimodal model
  std::string goal;                                      // the open task, so a look can prefer its elements
  int page_version = 0;                                  // element numbers belong to this look
};

struct Result {
  std::string text; // goes back to the model
  bool ok = true;
  bool blocker = false; // Chris said no, or the work is done as far as it may go: the goal driver does not send the bot on
  std::string shown = {}; // what the step shows in the chat, where the text is meant for the bot alone (empty: the text)
  std::string image;       // JPEG of the page, for the model after a navigation or a click
  bool navigated = false;  // open, click, back, Enter: the picture may go to the model
  Val snapshot;            // the full /elements document; the model sees a short form
  Val fs_evidence;         // server-generated, never accepted from model arguments
};
// A result whose text tells the bot what to do next; Chris reads in the step what happened.
inline Result told(std::string bot, std::string chat, bool ok = true, bool blocker = false) {
  Result r{std::move(bot), ok, blocker};
  r.shown = std::move(chat);
  return r;
}

inline Val fn(const char *name, const char *description, const char *params_json) {
  Val f = Val::object();
  f["name"] = name;
  f["description"] = description;
  f["parameters"] = jparse(params_json);
  Val t = Val::object();
  t["type"] = "function";
  t["function"] = f;
  return t;
}

// Chris's phone (a Samsung S23) through its control daemon on this host
// (devices/s23: loopback, a bearer token, one session). He alone starts that
// daemon. Without its token the phone tools are not offered at all, and
// s23pub on port 8720 is never spoken to from here.
inline std::string phone_token(const Config &cfg) {
  const std::string token = trim(slurp(cfg.s23_token_file));
  return token.size() >= 16 && cfg.s23_port != 8720 ? token : "";
}

// Same list, same order, for every request of a bot.
inline Val schemas(bool has_vm, bool phone = false) {
  Val list = Val::array();
  if (has_vm) {
    list.push(fn("shell",
                 "Run a bash command as user bot in your own Linux VM (home /home/bot). Output is shown live. "
                 "Use it to inspect, build, test, download, use git.",
                 R"({"type":"object","properties":{"command":{"type":"string","description":"bash command or script"},"timeout_s":{"type":"integer","description":"limit in seconds, default 300, at most 1800"}},"required":["command"]})"));
    list.push(fn("write_file",
                 "Create or replace a text file in your VM (relative paths are below /home/bot). Prefer this over heredocs. "
                 "A file below /home/bot/www is published on your website at once; an .html file there is shown to Chris as a live page in the chat.",
                 R"({"type":"object","properties":{"path":{"type":"string"},"content":{"type":"string"}},"required":["path","content"]})"));
    list.push(fn("read_file",
                 "Observe a real regular file below your own VM home: canonical path, byte count, SHA-256 and up to 8192 bytes of text. "
                 "metadata_only=true returns no contents. This is observation, not execution or a test.",
                 R"({"type":"object","properties":{"path":{"type":"string"},"metadata_only":{"type":"boolean"}},"required":["path"]})"));
    list.push(fn("delete_file",
                 "Delete a file or folder in your own VM only when Chris requests its removal. Never delete the VM home itself, "
                 "other users' data, or a path outside your home. For files in www, the published website is "
                 "synchronized immediately so obsolete URLs no longer serve old copies.",
                 R"({"type":"object","properties":{"path":{"type":"string","description":"file or folder below /home/bot"}},"required":["path"]})"));
    list.push(fn("browser_open", "Open a URL in your own VM browser (real Chrome, persistent profile: logins and cookies stay). Shows the page as browser_look does.",
                 R"({"type":"object","properties":{"url":{"type":"string"}},"required":["url"]})"));
    list.push(fn("browser_look",
                 "Read the current browser when its state is unknown: URL, title, visible text and numbered clickable elements "
                 "(kind, label, x/y). browser_open, browser_click, browser_type, browser_scroll, browser_wait, "
                 "browser_back and browser_flow already return an updated page with valid numbers; do not call browser_look "
                 "again between those actions unless their observation is incomplete.",
                 R"({"type":"object","properties":{}})"));
    list.push(fn("browser_read", "Read URL, title and the whole visible text of the current page (long pages, articles, order lists).",
                 R"({"type":"object","properties":{}})"));
    list.push(fn("browser_click",
                 "Click like a person: an element by its number n from the last browser_look (best), a point x/y of the window, or a visible "
                 "text (also part of a label, any case). Shows the page afterwards.",
                 R"({"type":"object","properties":{"n":{"type":"integer","description":"element number from browser_look"},"x":{"type":"number"},"y":{"type":"number"},"text":{"type":"string"},"selector":{"type":"string","description":"CSS selector, only if nothing else works"}}})"));
    list.push(fn("browser_type",
                 "Type into a field: by its number n from browser_look (it is clicked and its old text replaced), or into the focused field. "
                 "The controller verifies editable focus and the field value. enter:false only types, it does NOT submit. "
                 "To search, use enter:true or submit with browser_key Enter / browser_click afterwards. "
                 "Never type passwords, card numbers or codes: when a page wants a login, call browser_login.",
                 R"({"type":"object","properties":{"text":{"type":"string"},"n":{"type":"integer","description":"field number from browser_look"},"selector":{"type":"string"},"enter":{"type":"boolean","description":"press Enter afterwards"}},"required":["text"]})"));
    list.push(fn("browser_key", "Press a key in the browser: Enter, Tab, Escape, ArrowDown, ArrowUp, PageDown, Backspace.",
                 R"({"type":"object","properties":{"key":{"type":"string"}},"required":["key"]})"));
    list.push(fn("browser_login",
                 "A page wants a login (or a captcha, a passkey, a code by SMS): call this instead of typing anything. Chris gets your browser "
                 "live in the chat and logs in there himself (you never see what he types). You wait; then you see the page and go on. "
                 "The login stays in your browser for next time. No consent is needed for it.",
                 R"({"type":"object","properties":{"site":{"type":"string","description":"the site, e.g. amazon.de"},"reason":{"type":"string","description":"why, in German, one sentence"}},"required":["site"]})"));
    list.push(fn("browser_pay",
                 "At a checkout, when the page asks for a payment card: never type card data yourself. Call this with the shop, the price and "
                 "what is bought; Chris approves the purchase (by his rules) and picks a saved card, and the room types it into the page "
                 "(you never see it). Give the card number field: its number n from browser_look (a field, or the frame it sits in) or its "
                 "point x/y. Afterwards check the page and finish the order yourself. PayPal and the like: browser_login.",
                 R"j({"type":"object","properties":{"shop":{"type":"string"},"amount_eur":{"type":"number"},"what":{"type":"string","description":"what is bought, in German"},)j"
                 R"j("n":{"type":"integer","description":"card number field (or its frame) from browser_look"},"x":{"type":"number"},"y":{"type":"number"},)j"
                 R"j("order":{"type":"array","items":{"type":"string","enum":["exp","cvc","name"]},"description":"the fields after the number in the order the form has them (Tab), default exp, cvc, name"}},)j"
                 R"j("required":["shop","amount_eur","what"]})j"));
    list.push(fn("browser_wait", "Wait until the page has loaded and, if given, a text is on it (at most 15 s). Then shows the page.",
                 R"({"type":"object","properties":{"text":{"type":"string"},"seconds":{"type":"number"}}})"));
    list.push(fn("browser_scroll", "Scroll the page vertically; positive dy scrolls down.",
                 R"({"type":"object","properties":{"dy":{"type":"integer"}}})"));
    list.push(fn("browser_back", "Go back one page.", R"({"type":"object","properties":{}})"));
    list.push(fn("browser_flow", "One browser decision, followed by up to three read-only operations, one final page observation. "
                  "steps: first open(url), link_click(n from the current page), scroll(dy), or wait(seconds); "
                  "after that only scroll/wait. No typing, submits, payments or multiple clicks.",
                  R"MAG({"type":"object","properties":{"steps":{"type":"array","items":{"type":"object","properties":{"op":{"type":"string","enum":["open","link_click","scroll","wait"]},"url":{"type":"string"},"n":{"type":"integer"},"dy":{"type":"integer"},"seconds":{"type":"number"}},"required":["op"]}}},"required":["steps"]})MAG"));
    list.push(fn("goal_requirements", "Before finishing any browser goal, derive ALL independently checkable user requirements. "
                  "IDs must be unique. Persist these criteria once; after a user correction derive them anew.",
                  R"MAG({"type":"object","properties":{"requirements":{"type":"array","items":{"type":"object","properties":{"id":{"type":"string"},"need":{"type":"string"}},"required":["id","need"]}}},"required":["requirements"]})MAG"));
    list.push(fn("goal_finish",
                  "End the open task only after goal_requirements and page inspection. For EACH saved requirement provide "
                  "one proof: id, exact quote from the visible page and the observed URL. Missing/unseen quotes reject finish. "
                  "Summary is one or two German sentences. Shopping/search also needs witnessed item names and URLs.",
                  R"MAG({"type":"object","properties":{"summary":{"type":"string"},"proofs":{"type":"array","items":{"type":"object","properties":{"id":{"type":"string"},"url":{"type":"string"},"quote":{"type":"string"}},"required":["id","url","quote"]}},"items":{"type":"array","items":{"type":"object","properties":{"name":{"type":"string"},"url":{"type":"string"},"price":{"type":"string"}},"required":["name","url"]}}},"required":["summary","proofs"]})MAG"));
    list.push(fn("goal_blocked",
                 "End the open task because it cannot go on: a login, a captcha, or something that needs Chris (consent). "
                 "Say why in German. This is the only other way to stop; a plan in the text does not end the task.",
                 R"({"type":"object","properties":{"reason":{"type":"string","description":"why, in German, one or two sentences"},"kind":{"type":"string","enum":["login","captcha","consent","other"]}},"required":["reason"]})"));
    list.push(fn("goal_peer_review", "Ask the OTHER bot for an independent, read-only review of the planned result "
                  "using seen page excerpts and saved requirements; optionally ask a specific analytical subtask. "
                  "No browser or shared actions. Its advice cannot override server-side checks.",
                  R"MAG({"type":"object","properties":{"summary":{"type":"string","description":"the answer you plan to give the user"},"question":{"type":"string","description":"optional specific read-only review subtask"}},"required":["summary"]})MAG"));
    list.push(fn("share_file", "Post a file from your VM in the chat so Chris can open or download it.",
                 R"({"type":"object","properties":{"path":{"type":"string"},"name":{"type":"string"}},"required":["path"]})"));
    list.push(fn("goal_plan", "Optional durable execution plan: up to 12 generic steps with a test of completion. "
                  "Use it for multi-stage tasks, not for simple one-page visits.",
                  R"MAG({"type":"object","properties":{"steps":{"type":"array","items":{"type":"object","properties":{"id":{"type":"string"},"action":{"type":"string"},"done_when":{"type":"string"}},"required":["id","action","done_when"]}}},"required":["steps"]})MAG"));
    list.push(fn("goal_step", "Mark one planned step as done or blocked. Done requires an exact visible quote and its seen page URL.",
                  R"MAG({"type":"object","properties":{"id":{"type":"string"},"state":{"type":"string","enum":["done","blocked","pending"]},"note":{"type":"string"},"url":{"type":"string"},"quote":{"type":"string"}},"required":["id","state"]})MAG"));
  }
  list.push(fn("web_search", "Search the web (Brave) for current facts; returns sources with excerpts.",
               R"({"type":"object","properties":{"query":{"type":"string"}},"required":["query"]})"));
  list.push(fn("read_image", "Read the text in an image from the chat (OCR). You cannot see images otherwise.",
               R"({"type":"object","properties":{"name":{"type":"string","description":"file name of the image"}},"required":["name"]})"));
  list.push(fn("remember", "Store one durable fact in your long-term memory (kept when the room is emptied).",
               R"({"type":"object","properties":{"fact":{"type":"string"}},"required":["fact"]})"));
  list.push(fn("consent",
               "Ask before a consequential action: sending something to others (mail, message, form), buying (money), deleting data that is "
               "not yours or cannot come back, publishing outside, setting up a routine. Not for opening, reading, searching or logging in: "
               "those need no approval (a login is browser_login). Chris's rules decide: allowed at once, refused, or "
               "he gets a card in the chat and you wait for his yes. You call it yourself, right before the action, with exactly what will "
               "happen; never ask him in words instead (he cannot call tools, and a yes in the chat is no approval). Do only what it allowed. "
               "Card numbers and passwords never go into it or anywhere else.",
               R"j({"type":"object","properties":{"action":{"type":"string","enum":["send","buy","delete","publish","routine"]},)j"
               R"j("what":{"type":"string","description":"exactly what will happen, in German, one or two sentences"},)j"
               R"j("to":{"type":"string","description":"recipient, shop or site"},"amount_eur":{"type":"number","description":"buy: the price in euros"}},)j"
               R"j("required":["action","what"]})j"));
  list.push(fn("routine",
               "Routines: work you do again by yourself, at a time or on an event, without Chris asking each time (a morning briefing, a "
               "daily check, something to do with every new picture); Chris calls them jobs and sees each bot's in its sheet. action add "
               "sets one up (Chris approves it), list shows them, update changes one (name, instruction, when or bot; approved like add), "
               "remove, pause and resume change one, run starts one now. A job runs as yours, in your VM. When it is due you get its "
               "instruction as a message and answer it like a request of Chris.",
               R"j({"type":"object","properties":{"action":{"type":"string","enum":["add","list","update","remove","pause","resume","run"]},)j"
               R"j("id":{"type":"string","description":"update/remove/pause/resume/run: the routine's id or name"},"name":{"type":"string"},)j"
               R"j("instruction":{"type":"string","description":"add/update: what to do each time, as a request to yourself, in German"},)j"
               R"j("bot":{"type":"string","description":"add/update: which bot does it (id), default you"},)j"
               R"j("when":{"type":"object","description":"add/update: one of {"daily":"07:30"}, {"weekdays":"08:00"}, {"days":[1,3],"time":"18:00"} (1 = Monday), {"every_minutes":120}, {"once":"2026-11-14 18:00"}, {"event":"picture"} (Chris posts a picture), {"event":"job_done"} (a 3D model, picture or video he ordered is done), {"event":"file"} (a new file appears in your VM below /home/bot; optional "path":"Downloads" for one folder and "pattern":"*.pdf" for names; the message names the files; what your own run of it writes does not set it off)"}},)j"
               R"j("required":["action"]})j"));
  list.push(fn("skill",
               "The how-tos you and the other bot share: list them, read one, save one. A skill says when it applies, its steps, how to check "
               "the result and what needs Chris's approval. It describes work and grants no permission.",
               R"j({"type":"object","properties":{"action":{"type":"string","enum":["list","read","save"]},"name":{"type":"string"},)j"
               R"j("when":{"type":"string","description":"save: when the skill applies"},"steps":{"type":"string","description":"save: the steps"},)j"
               R"j("verify":{"type":"string","description":"save: how to check the result"},)j"
               R"j("approval":{"type":"string","description":"save: what needs Chris's approval first"}},"required":["action"]})j"));
  list.push(fn("backup",
               "A backup of the whole MAG system, when Chris asks for one: the room (chat, files, memories, skills, settings), Gitea and the "
               "configuration as an encrypted snapshot, and a save of every bot's VM (files, programs, browser data, site). action start "
               "begins it in the background (minutes); action status tells how the last ones went. scope system instead backs up the whole "
               "server (operating system, services, every bot VM, all data; models by their manifest) for a restore on new hardware "
               "(an hour or more). Restoring is Chris's: he does it in a bot's sheet or on the host, never you.",
               R"({"type":"object","properties":{"action":{"type":"string","enum":["start","status"]},"scope":{"type":"string","enum":["all","system"],"description":"default all"}},"required":["action"]})"));
  list.push(fn("models_3d",
               "List the 3D models in the chat (results of photo to 3D, uploaded .glb files) and the figures each one shows. "
               "Call it before scene_3d.",
               R"({"type":"object","properties":{}})"));
  list.push(fn("image_generate",
               "Paint a picture from words (FLUX.2 klein, on the server's graphics card). Use it when Chris asks for a picture, a drawing, an "
               "illustration or a photo of something that does not exist yet. Write the prompt in English, detailed: subject, style, light, "
               "composition; text that is to appear in the picture stays German, in quotes. The picture appears in the chat as its own "
               "message; it can then become a 3D model.",
               R"j({"type":"object","properties":{"prompt":{"type":"string","description":"what the picture shows, in English, detailed"},)j"
               R"j("shape":{"type":"string","enum":["square","wide","tall"],"description":"default square"}},"required":["prompt"]})j"));
  list.push(fn("photo_to_3d",
               "Make a 3D model of what a picture in the chat shows (photo to 3D, on the server's graphics card): its whole shape, the "
               "picture laid on it. Use it when Chris asks for a picture as 3D, a figure or a model to animate. Name the picture as the chat "
               "shows it ([Bild <name> ...]); without a name the newest picture is taken. It waits in the graphics card's line and takes "
               "several minutes; the model appears in the chat as its own message, and scene_3d can then animate it.",
               R"j({"type":"object","properties":{"image":{"type":"string","description":"the picture's file name as in the chat"},)j"
               R"j("quality":{"type":"string","enum":["fast","normal","high"],"description":"default normal"}}})j"));
  list.push(fn("video_generate",
               "Make a video WITH its sound (HyperFlow H3 Flash, a few-step MiniMax H3, on the server's graphics card): 5 or 10 seconds "
               "at 480p, with voices, noises and music as the words say. From words alone (no image), or from a picture in the chat "
               "as its first frame, or with as: reference the picture shows who or what is in the video (name it <Picture 1> in the "
               "words). Use it when Chris asks for a video, a clip or for a picture to come alive. Name the picture as the chat shows it "
               "([Bild <name> ...]). Write the prompt in MiniMax's own form, in English (only the spoken words stay in their language): "
               "three fields separated by blank lines: \"integrated_multimodal_description: [Shot 1] <style, e.g. Live-action, "
               "cinematic or 3D cartoon>, <shot and camera motion with amplitude and speed>, <who is where, what they do along the "
               "timeline>; [Shot 2] At 00:04.000, the camera cuts to ... only when wanted\", then \"overall_soundscape: <1-4 sentences of "
               "ambient and action sounds>\", then \"non_diegetic_music: <1-3 sentences, or N/A>\". Speech: describe the speaker and voice, "
               "then a stable ID and the verb, then the words: the old man with a deep, calm voice (S1) says: <d>[German] Komm her!</d> "
               "(two at once: (S1,S2)). Inside <d> only the language tag and Chris's words, verbatim, never translated; never make up "
               "lines. Put in exactly what Chris asked for and nothing else: no extra characters, events, objects or effects; "
               "with a picture refer to its people and place (\"the man in <Picture 1>\") instead of describing their looks. With a picture as first frame (or `continue`) the description starts from <Picture 1> and keeps its people, "
               "look and place. It waits in the graphics ""card's line behind other jobs and takes minutes (10 seconds take about three times as long as 5); the video appears in the chat as its "
               "own message, marked as made by AI with MiniMax H3. To make a video longer, give `continue` with the H3 video's file "
               "name as the chat shows it (or \"newest\"): a new part starts from its last frame, does what the prompt says (same "
               "people, place and sound) and the whole video, joined without a seam, comes as a new message.",
               R"j({"type":"object","properties":{"image":{"type":"string","description":"the picture's file name as in the chat; leave out for words alone"},)j"
               R"j("seconds":{"type":"integer","enum":[5,10],"description":"default 5"},)j"
               R"j("continue":{"type":"string","description":"an H3 video of the chat to make longer: its file name, or newest"},)j"
               R"j("as":{"type":"string","enum":["first","reference"],"description":"with a picture: its first frame (default) or a reference"},)j"
               R"j("prompt":{"type":"string","description":"in MiniMax's form: integrated_multimodal_description / overall_soundscape / non_diegetic_music, in English; spoken words verbatim in <d>[Language] ...</d>"}},"required":["prompt"]})j"));
  list.push(fn("scene_3d",
               "Build an animated 3D scene from 3D models in the chat (Blender). Every figure gets a skeleton by itself: an animal walks on its "
               "four legs and moves head and tail, somebody on two legs walks, nods and waves, a bird walks, pecks and flies, an insect or spider "
               "walks on all its legs, a snake or fish slithers, a vehicle drives; a thing moves as a whole. The scene appears in the "
               "chat at once, where Chris turns and plays it; he has a film of it rendered there when he wants one. The actions happen one after "
               "another in the order you give them. A fight is told with kick, punch or attack and a target: the one who is hit flies away, "
               "lands and gets up again. Anything else somebody on two legs does is do: motion with a query (about 150 recorded motions). "
               "Tell what Chris asked for with the actions that say it; do not replace a kick by a jump.",
               R"j({"type":"object","properties":{)j"
               R"j("title":{"type":"string","description":"short German title"},)j"
               R"j("actors":{"type":"array","maxItems":8,"description":"who is in the scene","items":{"type":"object","properties":{)j"
               R"j("name":{"type":"string","description":"your name for the figure, e.g. Fuchs"},)j"
               R"j("model":{"type":"string","description":"file name of its model, e.g. 3d-0d4b6d.glb"},)j"
               R"j("part":{"type":"integer","description":"number of the figure when the model shows several (see models_3d)"},)j"
               R"j("kind":{"type":"string","enum":["animal","human","bird","insect","snake","vehicle","object"],"description":"only when its shape is misread or it is a vehicle (car, train, boat: it drives); object moves as a whole without a skeleton"},)j"
               R"j("faces":{"type":"string","enum":["left","right","camera","away"],"description":"where the figure looks in the photo its model was made from; leave out if you do not know"},)j"
               R"j("size":{"type":"number","description":"scale factor, default 1"}},"required":["name","model"]}},)j"
               R"j("actions":{"type":"array","maxItems":12,"description":"what happens, in order; a short story of a few actions","items":{"type":"object","properties":{)j"
               R"j("actor":{"type":"string","description":"name of the actor"},)j"
               R"j("do":{"type":"string","enum":["walk_to","run_to","sneak_to","hop_to","jump_over","turn_to","look_at","turn","spin","jump","wave","nod","shake_head","wag_tail","wobble","grow","shrink","wait",)j"
               R"j("kick","punch","attack","fly_away","fall","sit","lie","sleep","crouch","bow","beg","stand","shake","sniff","eat","howl","dig","pounce","motion","pose",)j"
               R"j("fly_to","fly","flap","peck","drive_to","roll_to","open","close","turn_part","say","face","climb","vault","jump_down","shake_hands","high_five","hug"],)j"
               R"j("description":"kick, punch: somebody on two legs strikes (an animal: attack, pounce); with a target it goes there first and the target is thrown back. fly_away: the actor itself is thrown. fall: it falls down. sit ... pounce: animals only. fly_to (target), fly (up and round): anybody, a bird beats its wings. flap, peck: birds. drive_to: a vehicle. roll_to: a thing rolls like a ball. open, close, turn_part: a part of a thing or vehicle (lid, door, turret) opens, closes or turns. say: somebody speaks text, its mouth moves with the words. face: an expression. climb (onto the target; up a high wall hand over hand), vault (parkour over the target), jump_down: somebody on two legs. shake_hands, high_five, hug: two on two legs, with the target"},)j"
               R"j("target":{"type":"string","description":"for walk_to, run_to, sneak_to, hop_to, jump_over (a run-up and a leap over the other), turn_to, look_at, kick, punch, attack, pounce, fly_to, drive_to, roll_to, climb, vault, jump_down, shake_hands, high_five, hug: name of the other actor"},)j"
               R"j("part":{"type":"string","description":"pose: which hand, left_hand, right_hand or both_hands (an animal lifts a fore paw); open, close, turn_part: the part, by its side (top, front, back, left, right) or by name with its side (lid, door left, hood, trunk, drawer, turret)"},)j"
               R"j("where":{"type":"string","enum":["at","touch","point","head","up","forward","side"],"description":"pose: where the hand goes (at, touch, point need a target)"},)j"
               R"j("hand":{"type":"string","enum":["fist","open","point"],"description":"pose, motion: the shape of the hand"},)j"
               R"j("height":{"type":"number","description":"fly_to, fly: how high in metres"},)j"
               R"j("text":{"type":"string","description":"say: the words, in German, as spoken"},)j"
               R"j("via":{"type":"array","items":{"type":"string"},"description":"walk_to, run_to, sneak_to, hop_to: names of actors (or \"x, y\") the way goes past first, in order"},)j"
               R"j("expression":{"type":"string","enum":["smile","laugh","sad","frown","angry","surprised","blink"],"description":"face: what the face shows"},)j"
               R"j("query":{"type":"string","description":"motion: what somebody on two legs does, in a few English words; it is found among about 150 recorded motions (boxing, salsa dance, drunk walk, crawl, climb ladder, yoga, bow, gorilla, swordplay, throw, laugh, cry ...)"},)j"
               R"j("force":{"type":"number","description":"kick, punch, attack: 0 (a nudge) to 1 (with all its might: the target flies far)"},)j"
               R"j("far":{"type":"number","description":"kick, punch, attack, fly_away: how many metres the one who is hit flies, instead of force"},)j"
               R"j("from":{"type":"string","description":"fly_away: name of the actor it is thrown away from"},)j"
               R"j("together":{"type":"boolean","description":"start together with the action before it instead of after it"},)j"
               R"j("seconds":{"type":"number","description":"how long it takes; default: a natural pace"},)j"
               R"j("times":{"type":"integer","description":"jump, spin, nod, shake_head: how often"},)j"
               R"j("degrees":{"type":"number","description":"turn: angle, positive turns left; open: how far (default 100); turn_part: how far it turns (default 360)"},)j"
               R"j("factor":{"type":"number","description":"grow, shrink: by how much"}},"required":["actor","do"]}},)j"
               R"j("ground":{"type":"string","enum":["snow","grass","sand","stone","studio"]},)j"
               R"j("light":{"type":"string","enum":["day","evening","night","studio"]},)j"
               R"j("camera":{"type":"string","enum":["follow","orbit","high","low","wide","close"],"description":"how the camera moves: follows the figures (default), goes once round, from above, from below, from afar, close up"}},)j"
               R"j("required":["actors","actions"]})j"));
  if (phone) {
    list.push(fn("s23_status", "Chris's phone (Samsung S23): whether it is connected and how large its display is.", R"({"type":"object","properties":{}})"));
    list.push(fn("s23_tap", "Tap the phone's screen at a point, in device pixels.",
                 R"({"type":"object","properties":{"x":{"type":"integer"},"y":{"type":"integer"}},"required":["x","y"]})"));
    list.push(fn("s23_swipe", "Swipe on the phone's screen, in device pixels.",
                 R"j({"type":"object","properties":{"x1":{"type":"integer"},"y1":{"type":"integer"},"x2":{"type":"integer"},"y2":{"type":"integer"},)j"
                 R"j("ms":{"type":"integer","description":"how long, 1 to 5000, default 120"}},"required":["x1","y1","x2","y2"]})j"));
    list.push(fn("s23_text", "Type visible ASCII text into the phone.", R"({"type":"object","properties":{"text":{"type":"string"}},"required":["text"]})"));
    list.push(fn("s23_key", "Send one Android key to the phone, e.g. KEYCODE_HOME, KEYCODE_BACK or KEYCODE_ENTER.",
                 R"({"type":"object","properties":{"key":{"type":"string"}},"required":["key"]})"));
    list.push(fn("s23_screenshot", "Take a screenshot of the phone. You are told its size, not shown the picture.", R"({"type":"object","properties":{}})"));
  }
  // Stable schemas independent of current will state: no KV prefix churn.
  list.push(fn("will_set", "Choose one own goal in an unattended bot conversation, with a verifiable finish condition.",
               R"({"type":"object","properties":{"text":{"type":"string"},"done_when":{"type":"string"}},"required":["text","done_when"]})"));
  list.push(fn("will_progress", "Record factual progress on the existing own goal; do not claim a tool ran unless it did.",
               R"({"type":"object","properties":{"progress":{"type":"string"}},"required":["progress"]})"));
  list.push(fn("will_finish", "Finish your own goal only after at least one successful actual step.",
               R"({"type":"object","properties":{"progress":{"type":"string"}}})"));
  list.push(fn("will_drop", "Abandon your own goal; it stays closed until explicitly replaced.",
               R"({"type":"object","properties":{}})"));
  return list;
}

// A model whose every context token slows its decode (Qwen/GLM on one MI50:
// ~3.9 t/s at 2k, ~2.7 t/s at 12k) gets the long, rarely used schemas in
// short form. Nothing is taken away: tool_help gives the full schema of one
// tool in the turn that needs it, and the tool runs exactly as before.
inline const std::set<std::string> &lean_names() {
  static const std::set<std::string> names = {"scene_3d", "video_generate", "browser_pay", "backup", "photo_to_3d",
                                              "image_generate", "routine", "skill", "goal_peer_review"};
  return names;
}

inline Val lean(const Val &full) {
  Val out = Val::array();
  bool any = false;
  for (auto &def : full.asArr()) {
    const Val *f = def.find("function");
    const std::string name = f ? jstr(*f, "name") : "";
    if (!lean_names().count(name)) { out.push(def); continue; }
    std::string text = jstr(*f, "description");
    if (const size_t dot = text.find(". "); dot != std::string::npos) text.resize(dot + 1);
    text = clip(text, 220, "…") + " Before the first call, read its parameters with tool_help.";
    Val g = Val::object();
    g["name"] = name;
    g["description"] = text;
    g["parameters"] = jparse(R"({"type":"object"})");
    Val t = Val::object();
    t["type"] = "function";
    t["function"] = g;
    out.push(t);
    any = true;
  }
  if (any)
    out.push(fn("tool_help", "Full description and parameters of one tool that is offered in short form.",
                R"({"type":"object","properties":{"name":{"type":"string"}},"required":["name"]})"));
  return out;
}

inline std::string tool_help(const std::string &name, bool has_vm, bool phone) {
  for (auto &def : schemas(has_vm, phone).asArr())
    if (const Val *f = def.find("function"); f && jstr(*f, "name") == name) return mj::dump(*f);
  return "";
}

// Short label of a call for the step card.
inline std::string title(const std::string &name, const Val &args) {
  auto one = [](std::string s, size_t max) {
    for (auto &c : s) if (c == '\n' || c == '\r' || c == '\t') c = ' ';
    return clip(trim(s), max, "…");
  };
  if (name == "tool_help") return "Liest die Beschreibung von " + one(jstr(args, "name"), 60);
  if (name == "will_set") return "Setzt eigenes Ziel";
  if (name == "will_progress") return "Aktualisiert eigenes Ziel";
  if (name == "will_finish") return "Schließt eigenes Ziel ab";
  if (name == "will_drop") return "Gibt eigenes Ziel auf";
  if (name == "shell") return "$ " + one(jstr(args, "command"), 140);
  if (name == "delete_file") return "Löscht " + one(jstr(args, "path"), 90);
  if (name == "write_file") return "Schreibt und prüft " + one(jstr(args, "path"), 100);
  if (name == "read_file") return "Liest und prüft " + one(jstr(args, "path"), 100);
  if (name == "browser_open") return "Öffnet " + one(jstr(args, "url"), 120);
  if (name == "browser_read") return "Liest die Seite";
  if (name == "browser_look") return "Sieht sich die Seite an";
  if (name == "browser_click")
    return args.find("n") ? "Klickt Element " + std::to_string((long)jnum(args, "n"))
         : args.find("x") ? "Klickt auf " + std::to_string((long)jnum(args, "x")) + ", " + std::to_string((long)jnum(args, "y"))
         : "Klickt " + one(jstr(args, "text", jstr(args, "selector")), 80);
  if (name == "browser_type") return "Tippt " + one(jstr(args, "text"), 60) + (args.find("n") ? " in Feld " + std::to_string((long)jnum(args, "n")) : "");
  if (name == "browser_key") return "Taste " + one(jstr(args, "key"), 30);
  if (name == "browser_login") return "Braucht eine Anmeldung bei " + one(jstr(args, "site"), 60);
  if (name == "browser_pay") return "Bezahlung bei " + one(jstr(args, "shop"), 60);
  if (name == "browser_wait") return "Wartet" + (jstr(args, "text").empty() ? std::string() : " auf " + one(jstr(args, "text"), 60));
  if (name == "browser_scroll") return "Scrollt";
  if (name == "browser_back") return "Zurück";
  if (name == "goal_finish") return "Schließt den Auftrag ab";
  if (name == "goal_blocked") return "Auftrag blockiert: " + one(jstr(args, "reason"), 80);
  if (name == "share_file") return "Teilt " + one(jstr(args, "path"), 100);
  if (name == "web_search") return "Sucht: " + one(jstr(args, "query"), 120);
  if (name == "read_image") return "Liest Bild " + one(jstr(args, "name"), 80);
  if (name == "remember") return "Merkt sich etwas";
  if (name == "skill") {
    const std::string action = jstr(args, "action");
    return action == "save" ? "Speichert den Skill " + one(jstr(args, "name"), 60) : action == "read" ? "Liest den Skill " + one(jstr(args, "name"), 60) : "Sieht die Skills durch";
  }
  if (name == "consent") return "Fragt um Freigabe: " + one(jstr(args, "what"), 80);
  if (name == "routine") {
    const std::string action = jstr(args, "action");
    return action == "add" ? "Richtet den Job " + one(jstr(args, "name"), 60) + " ein" : action == "list" ? "Sieht die Jobs durch"
         : action == "update" ? "Ändert den Job " + one(jstr(args, "id"), 40)
         : "Job " + one(jstr(args, "id"), 40) + ": " + (action == "remove" ? "löschen" : action == "pause" ? "pausieren" : action == "resume" ? "fortsetzen" : action == "run" ? "jetzt ausführen" : action);
  }
  if (name == "models_3d") return "Sieht die 3D-Modelle durch";
  if (name == "backup") return jstr(args, "action") == "start" ? "Startet eine Sicherung von allem" : "Sieht nach den Sicherungen";
  if (name == "scene_3d") return "Baut die 3D-Szene " + one(jstr(args, "title", "ohne Titel"), 80);
  if (name == "image_generate") return "Malt ein Bild: " + one(jstr(args, "prompt"), 80);
  if (name == "video_generate") return "Macht ein Video: " + one(jstr(args, "prompt"), 80);
  if (name == "photo_to_3d") return "Macht ein 3D-Modell aus " + one(jstr(args, "image", "dem neuesten Bild"), 60);
  if (name == "s23_status") return "S23: Zustand";
  if (name == "s23_tap") return "S23: tippt auf " + std::to_string((long)jnum(args, "x")) + ", " + std::to_string((long)jnum(args, "y"));
  if (name == "s23_swipe") return "S23: wischt";
  if (name == "s23_text") return "S23: schreibt " + one(jstr(args, "text"), 60);
  if (name == "s23_key") return "S23: Taste " + one(jstr(args, "key"), 40);
  if (name == "s23_screenshot") return "S23: Bildschirmfoto";
  return name;
}

// Head and tail of a long output, with the place where the rest can be read.
inline std::string for_model(const std::string &out, const std::string &log_path, size_t budget = 6000) {
  const std::string clean = mj::utf8_fix(out);
  if (clean.size() <= budget) return clean;
  std::string note = "\n[… " + std::to_string(clean.size() - budget) + " Bytes ausgelassen";
  if (!log_path.empty()) note += "; vollständig in " + log_path;
  note += " …]\n";
  return mj::utf8_cut(clean, budget / 2) + note + tail(clean, budget / 2);
}

inline Result fail(const std::string &text) { return {"Fehler: " + text, false}; }

inline Result browser_result(const http::ClientResult &r, size_t budget = 6000);

// Up to 40 elements, the ones that matter for the open task first, then in
// number order. The full list stays on the result for the room.
inline std::string page_for_model(const Val &v, const std::string &goal, int version) {
  const std::string goal_low = lower(goal);
  struct Row { long n; int score; const Val *e; };
  std::vector<Row> rows;
  if (const Val *els = v.find("elements"); els && els->isArr())
    for (auto &e : els->asArr()) {
      const std::string label = lower(jstr(e, "label")), href = lower(jstr(e, "href")), kind = lower(jstr(e, "kind"));
      int score = 0;
      if (jbool(e, "password")) score += 8;
      if (kind == "search" || kind == "text" || kind == "textarea" || kind == "email") score += 5;
      if (!jstr(e, "price").empty()) score += 1;
      if (!href.empty()) score += 3;
      if (kind == "button" || kind == "submit") score += 2;
      std::string word;
      for (char c : goal_low + " ") {
        if (std::isalnum((unsigned char)c) || (unsigned char)c >= 0x80) word += c;
        else {
          if (word.size() >= 4 && (label.find(word) != std::string::npos || href.find(word) != std::string::npos)) score += 3;
          word.clear();
        }
      }
      if (jnum(e, "y") < 500) score += 1;
      rows.push_back({(long)jnum(e, "n"), score, &e});
    }
  std::vector<Row> ranked = rows;
  std::sort(ranked.begin(), ranked.end(), [](const Row &a, const Row &b) { return a.score != b.score ? a.score > b.score : a.n < b.n; });
  // Read-only full DOM remains in the persisted evidence ledger. The model
  // only needs the high-value clickable viewport controls for its next act.
  // On CPU the old 24 controls + 10 links + 2500 text chars cost ~2200 tokens.
  if (ranked.size() > 16) ranked.resize(16);
  std::sort(ranked.begin(), ranked.end(), [](const Row &a, const Row &b) { return a.n < b.n; });
  std::string out = "Seite-Version: " + std::to_string(version) + "\nSeite: " + clip(jstr(v, "title"), 140) + "\nURL: " + jstr(v, "url") + "\n";
  if (jbool(v, "blocked")) out += "Achtung: Die Seite zeigt eine Prüfung (Captcha). Nicht wiederholt versuchen; goal_blocked oder browser_login.\n";
  const double height = jnum(v, "height"), vh = jnum(v, "vh", 900), scroll = jnum(v, "scroll");
  if (height > vh) out += "Gescrollt " + std::to_string((long)scroll) + " von " + std::to_string((long)(height - vh)) + " px\n";
  out += "Elemente (Nummer gilt nur für Version " + std::to_string(version) + "):\n";
  for (auto &row : ranked) {
    const Val &e = *row.e;
    const std::string href = jstr(e, "href"), price = jstr(e, "price");
    // All links and metadata matter, not merely an e-commerce URL shape.
    out += std::to_string(row.n) + " " + jstr(e, "kind") + " \"" + clip(jstr(e, "label"), 100) + "\"";
    if (!price.empty()) out += " " + clip(price, 40);
    if (!href.empty()) out += " " + clip(href, 120);
    // Numbered DOM elements are operated by index. Their pixel coordinates
    // add no useful control information, but cost prompt tokens each step.
    if (row.n <= 0 && e.find("x") && e.find("y"))
      out += " (" + std::to_string((long)jnum(e, "x")) + "," + std::to_string((long)jnum(e, "y")) + ")";
    if (jbool(e, "password")) out += " Passwortfeld";
    else if (!jstr(e, "value").empty() &&
             (jstr(e, "kind") == "search" || jstr(e, "kind") == "text" ||
              jstr(e, "kind") == "textarea" || jstr(e, "kind") == "email" ||
              jstr(e, "kind") == "contenteditable" || jstr(e, "kind") == "combobox"))
      out += " Wert: \"" + clip(jstr(e, "value"), 110) + "\"";
    if (jbool(e, "checked")) out += " an";
    out += "\n";
  }
  if (rows.size() > ranked.size()) out += "… " + std::to_string(rows.size() - ranked.size()) + " weitere Elemente, nicht gezeigt\n";
  // DOM link inventory is separate from viewport click targets. It covers
  // actual hrefs further down the page and must not manufacture n indices.
  if (const Val *links = v.find("links"); links && links->isArr() && !links->asArr().empty()) {
    struct LinkRow { int score; size_t order; bool matched_goal; const Val *value; };
    std::set<std::string> shown;
    for (const auto &row : ranked) {
      const std::string href = jstr(*row.e, "href");
      if (!href.empty()) shown.insert(href);
    }
    std::vector<LinkRow> best;
    for (size_t i = 0; i < links->asArr().size(); ++i) {
      const Val &link = links->asArr()[i];
      const std::string href = jstr(link, "url"), label = lower(jstr(link, "name"));
      if (!starts_with(href, "https://") && !starts_with(href, "http://")) continue;
      if (href.size() > 700 || shown.count(href)) continue;
      int score = (!jstr(link, "price").empty() ? 4 : 0) + (label.size() >= 20 ? 2 : 0);
      bool matched_goal = false;
      std::string word;
      for (char c : goal_low + " ") {
        if (std::isalnum((unsigned char)c) || (unsigned char)c >= 0x80) word += c;
        else {
          if (word.size() >= 4 && label.find(word) != std::string::npos) {
            score += 5;
            matched_goal = true;
          }
          word.clear();
        }
      }
      best.push_back({score, i, matched_goal, &link});
    }
    std::sort(best.begin(), best.end(), [](const LinkRow &a, const LinkRow &b) {
      return a.score != b.score ? a.score > b.score : a.order < b.order;
    });
    if (!best.empty()) {
      out += "Weitere echte Seitenlinks (auch unterhalb des sichtbaren Bereichs; keine Klicknummer):\n";
      // Avoid copying long unrelated navigation menus into every CPU
      // decision. If no task terms match, retain a tiny fallback so a bot
      // can still open a link on tasks without specific keywords.
      const bool relevant = std::any_of(best.begin(), best.end(),
                                        [](const LinkRow &v) { return v.matched_goal; });
      const size_t limit = relevant ? 4 : 2;
      size_t count = 0;
      for (const auto &row : best) {
        if (count >= limit) break;
        if (relevant && !row.matched_goal) continue;
        const Val &link = *row.value;
        out += "- " + clip(jstr(link, "name"), 100);
        if (!jstr(link, "price").empty()) out += " | " + clip(jstr(link, "price"), 35);
        out += " | " + jstr(link, "url") + "\n";
        ++count;
      }
      if (best.size() > count) out += "… " + std::to_string(best.size() - count) + " weitere echte URLs im Seiten-Snapshot\n";
    }
  }
  // Interactive pages already expose their relevant content in numbered
  // controls, titles and selected direct hrefs. Spend more text budget only
  // when there are few usable DOM elements (e.g. article/document pages).
  const size_t text_limit = ranked.size() >= 4 ? 550 : 1200;
  out += "Text (Anfang):\n" + clip(jstr(v, "text"), text_limit, "\n…[gekürzt]");
  if (jstr(v, "text").size() > text_limit)
    out += "\nFür mehr Text browser_read; vollständige DOM-Links bleiben als Belege gespeichert.";
  return out;
}

// The browser as a person sees it. The model gets a short page; the full
// document stays on the result. The picture goes to the step, and along for
// the model when the caller asks.
inline Result look(Ctx &ctx, const std::string &vm) {
  const auto r = ctx.guests.browser(vm, "GET", "/elements", "", 30, ctx.cancel);
  if (!r.error.empty() || r.status != 200) return browser_result(r, 1500);
  // Text-only CPU goals need DOM text and numbered elements, not a JPEG
  // download at every look/scroll. Keep images when the bot has vision or
  // Chris explicitly enables step-shot capture for the room.
  http::ClientResult pic;
  if (ctx.capture_browser_shot)
    pic = ctx.guests.browser(vm, "GET", "/screenshot.jpg?scale=0.5", "", 20, ctx.cancel);
  const Val v = jparse(r.body);
  Result out;
  out.ok = true;
  out.snapshot = v;
  out.text = page_for_model(v, ctx.goal, ctx.page_version > 0 ? ctx.page_version : 1);
  if (ctx.capture_browser_shot && pic.status == 200 && pic.body.size() > 100) {
    if (ctx.shot) ctx.shot(pic.body);
    out.image = pic.body;
  }
  return out;
}

// Old guest controllers serialize CDP exceptionDetails as JSON inside the
// HTTP error string. Extract the useful message before applying any limit.
// This also works with existing guests; no VM rebuild is needed.
inline std::string browser_error_detail(const std::string &raw) {
  const std::string prefix = "Browser script: ";
  if (!starts_with(raw, prefix)) return raw;
  const Val details = jparse(raw.substr(prefix.size()));
  if (!details.isObj()) return raw;
  const Val *exception = details.find("exception");
  std::string message;
  if (exception) {
    message = jstr(*exception, "description", jstr(*exception, "value"));
    // The description may include a long stack trace. The first line is
    // the actual exception, including the stale/missing element number.
    const size_t end = message.find_first_of("\r\n");
    if (end != std::string::npos) message.resize(end);
  }
  if (trim(message).empty()) message = jstr(details, "text", "Unbekannter JavaScript-Fehler");
  return prefix + message;
}

inline Result browser_result(const http::ClientResult &r, size_t budget) {
  if (!r.error.empty()) return fail("Browser nicht erreichbar: " + r.error);
  if (r.status != 200) return fail("Browser HTTP " + std::to_string(r.status) + ": " + clip(browser_error_detail(jstr(jparse(r.body), "error", r.body)), 300));
  Val v = jparse(r.body);
  if (v.isObj()) {
    // Transport details are of no use to the model.
    Val slim = Val::object();
    for (auto &kv : *v.obj)
      if (kv.first != "udp_transport" && kv.first != "udp_port") slim[kv.first] = kv.second;
    return {clip(mj::dump(slim), budget, " …[gekürzt]"), true};
  }
  return {clip(r.body, budget, " …[gekürzt]"), true};
}

inline Result web_search(const Ctx &ctx, const std::string &query) {
  if (!ctx.web) return fail("Internet ist in den Einstellungen ausgeschaltet.");
  const std::string key = ctx.room.cfg.brave_key;
  if (key.empty()) return fail("Websuche ist nicht eingerichtet (kein Brave-Schlüssel).");
  if (trim(query).empty() || query.size() > 600) return fail("Suchanfrage fehlt oder ist zu lang.");
  http::ClientOptions opt;
  opt.direct = false; // through the audit web proxy of the unit environment
  opt.timeout_s = 30;
  opt.cancel = ctx.cancel;
  opt.headers = {{"Accept", "application/json"}, {"X-Subscription-Token", key}};
  const auto res = http::fetch("https://api.search.brave.com/res/v1/llm/context?q=" + url_encode(query) +
                                   "&country=DE&search_lang=de&maximum_number_of_urls=5&maximum_number_of_snippets=15",
                               opt);
  if (!res.ok()) return fail("Suche nicht erreichbar (" + (res.error.empty() ? "HTTP " + std::to_string(res.status) : res.error) + ").");
  Val v = jparse(res.body);
  const Val *grounding = v.find("grounding");
  const Val *generic = grounding ? grounding->find("generic") : nullptr;
  if (!generic || !generic->isArr() || generic->asArr().empty()) return fail("Keine Treffer.");
  std::string out;
  int n = 0;
  for (auto &hit : generic->asArr()) {
    const std::string url = jstr(hit, "url");
    if (!starts_with(url, "http")) continue;
    out += "## " + clip(jstr(hit, "title"), 200) + "\n" + clip(url, 500) + "\n";
    if (const Val *snips = hit.find("snippets"); snips && snips->isArr()) {
      size_t used = 0;
      for (auto &s : snips->asArr()) {
        if (used > 1400) break;
        const std::string text = clip(s.asStr(), 700, "…");
        out += text + "\n";
        used += text.size();
      }
    }
    out += "\n";
    if (++n >= 5) break;
  }
  if (out.empty()) return fail("Keine Treffer.");
  return {clip(out, 7000, "\n…[gekürzt]"), true};
}

inline Result read_image(const Ctx &ctx, const std::string &name) {
  // Newest attachment whose name matches (exact first, then case-insensitive part).
  std::string stored;
  const std::string want = lower(trim(name));
  const auto all = ctx.room.all();
  for (int pass = 0; pass < 2 && stored.empty(); ++pass)
    for (auto it = all.rbegin(); it != all.rend() && stored.empty(); ++it)
      if (const Val *atts = it->find("attachments"); atts && atts->isArr())
        for (auto &a : atts->asArr()) {
          if (jstr(a, "kind") != "image") continue;
          const std::string n = lower(jstr(a, "name"));
          if (pass == 0 ? n == want : (!want.empty() && n.find(want) != std::string::npos)) { stored = jstr(a, "file"); break; }
        }
  const std::string path = ctx.room.file_path(stored);
  if (path.empty() || !exists(path)) return fail("Kein Bild mit diesem Namen im Chat.");
  RunOptions opt;
  opt.timeout_s = 120;
  opt.cancel = ctx.cancel;
  const RunResult r = run({"tesseract", path, "stdout", "-l", "deu+eng", "--psm", "3"}, opt);
  if (r.code != 0) return fail("Texterkennung fehlgeschlagen.");
  const std::string text = trim(r.out);
  return {text.empty() ? "(Kein Text im Bild erkannt.)" : clip(text, 8000, "\n…[gekürzt]"), true};
}

// One call to the phone's control daemon. Everything but the status needs
// the daemon's single session: it is taken for this call and given back.
inline Result phone(const std::string &name, const Val &args, Ctx &ctx) {
  const Config &cfg = ctx.room.cfg;
  const std::string token = phone_token(cfg);
  if (token.empty()) return fail("Die S23-Steuerung ist nicht eingerichtet. Chris startet sie selbst.");
  auto ask = [&](const std::string &method, const std::string &path, const std::string &body, const std::string &session) {
    http::ClientOptions opt;
    opt.method = method;
    opt.body = body;
    opt.timeout_s = 8;
    opt.connect_timeout_s = 2;
    opt.cancel = ctx.cancel;
    opt.headers = {{"Authorization", "Bearer " + token}, {"Content-Type", "application/json"}};
    if (!session.empty()) opt.headers.push_back({"X-S23-Session", session});
    return http::fetch("http://127.0.0.1:" + std::to_string(cfg.s23_port) + path, opt);
  };
  const char *down = "Die S23-Steuerung ist nicht erreichbar. Chris startet sie selbst.";
  if (name == "s23_status") {
    const auto res = ask("GET", "/v1/status", "", "");
    if (!res.error.empty() || !res.status) return fail(down);
    return res.status == 200 ? Result{clip(res.body, 2000), true} : fail("S23 antwortet mit HTTP " + std::to_string(res.status) + ".");
  }
  std::string method = "POST", path;
  Val body = Val::object();
  if (name == "s23_tap") {
    path = "/v1/input/tap";
    for (const char *key : {"x", "y"}) body[key] = (double)(long)jnum(args, key);
  } else if (name == "s23_swipe") {
    path = "/v1/input/swipe";
    for (const char *key : {"x1", "y1", "x2", "y2"}) body[key] = (double)(long)jnum(args, key);
    body["ms"] = (double)std::clamp((long)jnum(args, "ms", 120), 1L, 5000L);
  } else if (name == "s23_text") {
    path = "/v1/input/text";
    body["text"] = jstr(args, "text");
  } else if (name == "s23_key") {
    path = "/v1/input/key";
    body["key"] = jstr(args, "key");
  } else if (name == "s23_screenshot") {
    method = "GET";
    path = "/v1/screenshot";
  } else {
    return fail("Unbekanntes Werkzeug: " + name);
  }
  const auto open = ask("POST", "/v1/session", "{}", "");
  if (!open.error.empty() || !open.status) return fail(down);
  if (open.status == 409) return fail("Das Handy wird gerade von jemand anderem gesteuert.");
  const std::string session = jstr(jparse(open.body), "session");
  if (open.status != 200 || session.empty()) return fail("Die S23-Steuerung hat keine Sitzung gegeben (HTTP " + std::to_string(open.status) + ").");
  const auto res = ask(method, path, method == "GET" ? "" : mj::dump(body), session);
  ask("DELETE", "/v1/session", "", session);
  if (!res.error.empty() || !res.status) return fail(down);
  if (res.status != 200) return fail("S23 " + path + ": HTTP " + std::to_string(res.status) + " " + clip(res.body, 300));
  if (name == "s23_screenshot") return {"Bildschirmfoto aufgenommen (" + std::to_string(res.body.size()) + " Bytes). Du siehst es nicht.", true};
  return {res.body.empty() ? "ok" : clip(res.body, 2000), true};
}

// Host-authored observation in the assigned guest, never model-authored stdout.
// Only regular files below the bot's home; return a bounded preview and hash.
inline Val observe_file(vm::Guests &guests, const std::string &vm, const std::string &path,
                        bool metadata_only, const Cancel *cancel = nullptr) {
  if (path.empty() || path.size() > 4096 || path.find('\0') != std::string::npos) return Val();
  const std::string code = R"MAGPY(import os,sys,stat,hashlib,json
home=os.path.realpath(os.path.expanduser('~'))
p=os.path.realpath(os.path.join(home,sys.argv[1]))
if p==home or not p.startswith(home+os.sep): sys.exit('outside home')
fd=os.open(p,os.O_RDONLY|os.O_NONBLOCK|os.O_NOFOLLOW)
with os.fdopen(fd,'rb') as f:
 if not stat.S_ISREG(os.fstat(f.fileno()).st_mode): sys.exit('not a regular file')
 h=hashlib.sha256(); n=0; preview=b''
 while True:
  b=f.read(65536)
  if not b: break
  h.update(b); n+=len(b)
  if sys.argv[2]=='text' and len(preview)<8192: preview+=b[:8192-len(preview)]
 print(json.dumps({'path':p,'bytes':n,'sha256':h.hexdigest(),'preview':preview.decode('utf-8','replace'),'truncated':sys.argv[2]=='text' and n>len(preview)},ensure_ascii=False))
)MAGPY";
  const auto r = guests.exec(vm, "/usr/bin/python3 -I -c " + shell_quote(code) +
                              " " + shell_quote(path) + (metadata_only ? " meta" : " text"),
                              60, cancel, {});
  if (r.code != 0 || r.cancelled || r.timed_out || r.failed_to_start || r.log_path.empty()) return Val();
  Val v = jparse(trim(r.out));
  const std::string hash = jstr(v, "sha256");
  if (!v.isObj() || jstr(v, "path").empty() || !v.find("bytes") ||
      hash.size() != 64 || hash.find_first_not_of("0123456789abcdef") != std::string::npos) return Val();
  return v;
}

inline Result call(const std::string &name, const Val &args, Ctx &ctx) {
  if (starts_with(name, "s23_")) return phone(name, args, ctx);
  const std::string vm = jstr(ctx.bot, "vm");
  const bool has_vm = vm::valid_name(vm);
  auto need_vm = [&]() -> bool { return has_vm; };
  if (name == "tool_help") {
    const std::string text = tool_help(jstr(args, "name"), has_vm, true);
    if (text.empty()) return fail("Kein Werkzeug dieses Namens hat eine Kurzform.");
    return {text, true};
  }

  if (name == "shell") {
    if (!need_vm()) return fail("Du hast keine eigene VM.");
    const std::string command = jstr(args, "command");
    if (trim(command).empty()) return fail("Kein Befehl angegeben.");
    int timeout = (int)jnum(args, "timeout_s", 300);
    timeout = std::max(5, std::min(timeout, std::min(1800, ctx.room.cfg.tool_timeout_s * 2)));
    const auto r = ctx.guests.exec(vm, command, timeout, ctx.cancel, ctx.output);
    if (r.failed_to_start) return fail(r.out);
    if (r.cancelled) return {"abgebrochen (Stop)\n" + for_model(r.out, r.log_path, 2000), false};
    if (r.timed_out)
      return {"Zeitlimit von " + std::to_string(timeout) + " s überschritten; der Befehl wurde beendet.\n" +
                  for_model(r.out, r.log_path, 3000), false};
    Result out{"exit=" + std::to_string(r.code) + "\n" + for_model(r.out, r.log_path), r.code == 0};
    if (r.code >= 0 && !r.log_path.empty()) {
      out.fs_evidence = Val::object();
      out.fs_evidence["kind"] = "command_exited";
      out.fs_evidence["exit"] = r.code;
      out.fs_evidence["output_sha256"] = sha256_hex(r.out); // observed output, not proof of task completion
    }
    return out;
  }
  if (name == "delete_file") {
    if (!need_vm()) return fail("Du hast keine eigene VM.");
    const std::string path = trim(jstr(args, "path"));
    if (path.empty()) return fail("Pfad fehlt.");
    // Same boundary as the owner file manager: the guest resolves symlinks
    // and refuses home/outside-home paths before removing anything.
    const std::string script = "python3 -c " + shell_quote(
        "import os,sys,shutil\n"
        "home=os.path.realpath(os.path.expanduser('~'))\n"
        "p=os.path.realpath(os.path.join(home,sys.argv[1]))\n"
        "if p==home or not p.startswith(home+os.sep): sys.exit('Pfad außerhalb der VM oder Home-Verzeichnis')\n"
        "if os.path.isdir(p) and not os.path.islink(p): shutil.rmtree(p)\n"
        "else: os.remove(p)\n"
        "print(p)\n") + " " + shell_quote(path);
    const auto r = ctx.guests.exec(vm, script, 60, ctx.cancel, {});
    if (r.cancelled) return {"abgebrochen (Stop)", false};
    if (r.timed_out) return fail("Löschen hat das Zeitlimit überschritten.");
    if (r.code != 0) return fail("Löschen fehlgeschlagen: " + clip(trim(r.out), 300));
    const std::string deleted = trim(r.out);
    const std::string www = env("MAG_ROOM_GUEST_HOME", "/home/bot") + "/www";
    if (deleted == www || starts_with(deleted, www + "/")) {
      const std::string why = site::publish(ctx.guests, vm, ctx.cancel);
      if (!why.empty()) return fail("Datei gelöscht, aber Website noch nicht aktualisiert: " + why);
      return {"Gelöscht und Website aktualisiert: " + deleted, true};
    }
    return {"Gelöscht: " + deleted, true};
  }
  if (name == "read_file") {
    if (!need_vm()) return fail("Du hast keine eigene VM.");
    const Val seen = observe_file(ctx.guests, vm, jstr(args, "path"), jbool(args, "metadata_only"), ctx.cancel);
    if (!seen.isObj()) return fail("Datei nicht beobachtet: fehlt, nicht lesbar oder außerhalb des eigenen Home.");
    Result out{mj::dump(seen), true};
    out.fs_evidence = Val::object();
    out.fs_evidence["kind"] = "read_verified";
    out.fs_evidence["path"] = jstr(seen, "path");
    out.fs_evidence["sha256"] = jstr(seen, "sha256");
    out.fs_evidence["bytes"] = *seen.find("bytes");
    return out;
  }
  if (name == "write_file") {
    if (!need_vm()) return fail("Du hast keine eigene VM.");
    const std::string path = jstr(args, "path");
    const Val *content = args.find("content");
    if (path.empty() || !content || content->type != Val::STR) return fail("path und content sind nötig.");
    const auto r = ctx.guests.write(vm, path, content->str, false, ctx.cancel);
    if (r.cancelled) return {"abgebrochen (Stop)", false};
    if (r.code != 0) return fail("Schreiben fehlgeschlagen: " + clip(trim(r.out), 600));
    const Val seen = observe_file(ctx.guests, vm, path, true, ctx.cancel);
    if (!seen.isObj() || jstr(seen, "sha256") != sha256_hex(content->str) ||
        jnum(seen, "bytes") != (double)content->str.size())
      return fail("Schreibversuch beendet, aber Rücklesen/Hash-Abgleich nicht bestätigt. Nicht als gespeichert oder getestet melden.");
    std::string text = clip(trim(r.out), 400);
    text += "\nDatei zurückgelesen: " + jstr(seen, "path") + ", SHA-256 " + jstr(seen, "sha256");
    // "saved <path> <n> bytes": a file of the bot's site goes online at once.
    const std::string rel = site::rel_path(jstr(seen, "path"));
    if (!rel.empty()) {
      const std::string error = site::publish(ctx.guests, vm, ctx.cancel);
      const std::string low = lower(rel);
      if (!error.empty()) text += "\nNicht veröffentlicht: " + error;
      else if (ends_with(low, ".html") || ends_with(low, ".htm")) {
        if (ctx.page) ctx.page(site::page(jstr(ctx.bot, "id"), rel, site::title(content->str)));
        text += "\nVeröffentlicht: " + site::base_url(ctx.bot) + "/" + rel + " (Chris sieht die Seite live im Chat.)";
      } else text += "\nVeröffentlicht: " + site::base_url(ctx.bot) + "/" + rel;
    }
    Result out{text, true};
    out.fs_evidence = Val::object();
    out.fs_evidence["kind"] = "write_verified";
    out.fs_evidence["path"] = jstr(seen, "path");
    out.fs_evidence["sha256"] = jstr(seen, "sha256");
    out.fs_evidence["bytes"] = *seen.find("bytes");
    return out;
  }
  if (starts_with(name, "browser_")) {
    if (!need_vm()) return fail("Du hast keine eigene VM.");
    if (!ctx.web && name == "browser_open") return fail("Internet ist in den Einstellungen ausgeschaltet.");
    // After every action the page as it is now: numbered elements for the
    // model, a picture for the step in the chat.
    const auto acted = [&](const http::ClientResult &r) -> Result {
      if (!r.error.empty() || r.status != 200) {
        // A miss is no end: the page as it is now goes along, so the next try picks a number from it.
        Result miss = browser_result(r, 1500);
        if (r.error.empty()) {
          const Result now = look(ctx, vm);
          if (now.ok && now.snapshot.isObj()) {
            // The action failed, but the replacement observation is real.
            // Keep its versioned DOM in sync with the controller's new list.
            // Never automatically retry the old click or mark it successful.
            miss.snapshot = now.snapshot;
            miss.text += "\nDie Seite jetzt; die alte Elementliste ist ungültig. Wähle das Ziel anhand dieser neuen Seite, nicht anhand der alten Nummer:\n" + now.text;
          }
        }
        return miss;
      }
      if (env("MAG_ROOM_BROWSER_ADDR").empty()) usleep(350000); // what the click or key set off
      return look(ctx, vm);
    };
    auto nav = [&](Result r) { r.navigated = true; return r; };
    if (name == "browser_flow") {
      const Val *steps = args.find("steps");
      if (!steps || !steps->isArr() || steps->asArr().empty() || steps->asArr().size() > 4)
        return fail("browser_flow erwartet 1 bis 4 Schritte.");
      // Validate the entire sequence BEFORE opening a URL or clicking.
      // Otherwise a bad later step can leave the browser half-mutated.
      for (size_t i = 0; i < steps->asArr().size(); ++i) {
        const Val &step = steps->asArr()[i];
        const std::string op = jstr(step, "op");
        const double dy = jnum(step, "dy", 600);
        const double seconds = jnum(step, "seconds", 1);
        const bool open = i == 0 && op == "open" && ctx.web &&
                          starts_with(jstr(step, "url"), "https://") &&
                          jstr(step, "url").size() > 8;
        const bool link = i == 0 && op == "link_click" && step.find("n") &&
                          jnum(step, "n", -1) >= 0;
        const bool scroll = op == "scroll" && std::isfinite(dy) && std::abs(dy) <= 5000;
        const bool wait = op == "wait" && std::isfinite(seconds) &&
                          seconds >= 0 && seconds <= 15;
        if (!step.isObj() || !(open || link || scroll || wait))
          return fail("Browserfolge vollständig abgelehnt: unsicherer oder ungültiger Teilschritt.");
      }
      bool navigated = false;
      for (size_t i = 0; i < steps->asArr().size(); ++i) {
        if (ctx.cancel && ctx.cancel->stopped()) return fail("Abgebrochen (Stop).");
        const Val &s = steps->asArr()[i];
        const std::string op = jstr(s, "op");
        http::ClientResult r;
        if (op == "open" && i == 0 && ctx.web && starts_with(jstr(s, "url"), "https://")) {
          r = ctx.guests.browser(vm, "GET", "/navigate?url=" + url_encode(jstr(s, "url")), "", 60, ctx.cancel);
          navigated = true;
        } else if (op == "link_click" && i == 0 && s.find("n")) {
          Val body = Val::object(); body["n"] = jnum(s, "n");
          r = ctx.guests.browser(vm, "POST", "/click", mj::dump(body), 45, ctx.cancel);
          navigated = true;
        } else if (op == "scroll") {
          Val body = Val::object(); body["dy"] = std::to_string((int)jnum(s, "dy", 600));
          r = ctx.guests.browser(vm, "POST", "/scroll", mj::dump(body), 30, ctx.cancel);
        } else if (op == "wait") {
          Val body = Val::object(); body["ms"] = std::clamp(jnum(s, "seconds", 1) * 1000, 100.0, 15000.0);
          r = ctx.guests.browser(vm, "POST", "/wait", mj::dump(body), 30, ctx.cancel);
        } else return fail("browser_flow: nur eine erste Navigation (https-URL oder geprüfter Link), danach scroll/wait.");
        if (!r.error.empty() || r.status != 200) {
          // A flow can also lose a numbered DOM element after rendering.
          // Observe again without replaying any action from the flow.
          Result miss = browser_result(r, 1500);
          if (r.error.empty()) {
            Result now = look(ctx, vm);
            if (now.ok && now.snapshot.isObj()) {
              miss.snapshot = now.snapshot;
              miss.text += "\nDie Seite jetzt; alte Elementnummern nicht wiederverwenden:\n" + now.text;
            }
          }
          return miss;
        }
      }
      Result final_page = look(ctx, vm);
      final_page.navigated = navigated;
      if (final_page.ok) final_page.text = "Browser-Folge abgeschlossen (" + std::to_string(steps->asArr().size()) + " Schritte).\n" + final_page.text;
      return final_page;
    }
    if (name == "browser_open") {
      const std::string url = jstr(args, "url");
      if (url.empty()) return fail("url fehlt.");
      return nav(acted(ctx.guests.browser(vm, "GET", "/navigate?url=" + url_encode(url), "", 60, ctx.cancel)));
    }
    if (name == "browser_look") return look(ctx, vm);
    if (name == "browser_read") {
      const auto r = ctx.guests.browser(vm, "GET", "/read", "", 30, ctx.cancel);
      Result out = browser_result(r, 9000);
      // The full read participates in the same URL-scoped evidence ledger as
      // /elements; the room never invents text that the controller did not send.
      if (out.ok) {
        Val page = jparse(r.body);
        if (page.isObj() && !jstr(page, "url").empty()) out.snapshot = page;
      }
      return out;
    }
    if (name == "browser_back") return nav(acted(ctx.guests.browser(vm, "GET", "/back", "", 30, ctx.cancel)));
    if (name == "browser_click") {
      Val body = Val::object();
      if (args.find("n")) body["n"] = jnum(args, "n");
      else if (args.find("x") && args.find("y")) { body["x"] = jnum(args, "x"); body["y"] = jnum(args, "y"); }
      else if (!jstr(args, "text").empty()) body["text"] = jstr(args, "text");
      else if (!jstr(args, "selector").empty()) body["selector"] = jstr(args, "selector");
      else return fail("n, x/y, text oder selector ist nötig.");
      return nav(acted(ctx.guests.browser(vm, "POST", "/click", mj::dump(body), 45, ctx.cancel)));
    }
    if (name == "browser_type") {
      Val body = Val::object();
      body["text"] = jstr(args, "text");
      if (args.find("n")) body["n"] = jnum(args, "n");
      else if (!jstr(args, "selector").empty()) body["selector"] = jstr(args, "selector");
      const bool enter = jbool(args, "enter");
      body["enter"] = enter;
      const auto typed = ctx.guests.browser(vm, "POST", "/type", mj::dump(body), 60, ctx.cancel);
      if (!typed.error.empty() || typed.status != 200) return acted(typed);
      // HTTP success is not proof that an editable field received text.
      const Val ack = jparse(typed.body);
      if (!jbool(ack, "typed_verified"))
        return fail("Der Browser hat die Eingabe im aktiven Feld nicht bestätigt. "
                    "Mit browser_look das Feld prüfen und über n/selector erneut versuchen.");
      Result seen = acted(typed);
      if (seen.ok)
        seen.text = "Eingabe im aktiven Feld verifiziert. " +
                    std::string(enter ? "Enter wurde ausgelöst; Seitenänderung anhand URL/Ergebnissen prüfen.\n"
                                      : "Enter wurde NICHT gedrückt; Eingabe allein startet keine Suche. "
                                        "Jetzt browser_key Enter oder den Suchbutton verwenden.\n") + seen.text;
      return seen;
    }
    if (name == "browser_key") {
      const std::string key = jstr(args, "key");
      static const std::set<std::string> keys = {"Enter", "Tab", "Escape", "ArrowDown", "ArrowUp", "ArrowLeft", "ArrowRight", "PageDown", "PageUp", "Backspace", "Home", "End", "Space"};
      if (!keys.count(key)) return fail("Taste: Enter, Tab, Escape, ArrowDown, ArrowUp, ArrowLeft, ArrowRight, PageDown, PageUp, Backspace, Home, End oder Space.");
      Result pressed = acted(ctx.guests.browser(vm, "GET", "/key?key=" + url_encode(key == "Space" ? " " : key), "", 30, ctx.cancel));
      if (key == "Enter") pressed.navigated = true;
      return pressed;
    }
    if (name == "browser_wait") {
      Val body = Val::object();
      body["ms"] = std::clamp(jnum(args, "seconds", 2) * 1000, 100.0, 15000.0);
      if (!jstr(args, "text").empty()) body["text"] = jstr(args, "text");
      const auto r = ctx.guests.browser(vm, "POST", "/wait", mj::dump(body), 30, ctx.cancel);
      if (!r.error.empty() || r.status != 200) return browser_result(r, 1500);
      Result seen = look(ctx, vm);
      if (!jstr(args, "text").empty() && !jbool(jparse(r.body), "found")) seen.text = "»" + jstr(args, "text") + "« ist nach dem Warten nicht auf der Seite.\n" + seen.text;
      return seen;
    }
    if (name == "browser_scroll") {
      Val body = Val::object();
      body["dy"] = std::to_string((int)jnum(args, "dy", 600)); // text: older controllers ignore a number
      return acted(ctx.guests.browser(vm, "POST", "/scroll", mj::dump(body), 30, ctx.cancel));
    }
    return fail("Unbekanntes Browser-Werkzeug.");
  }
  if (name == "share_file") {
    if (!need_vm()) return fail("Du hast keine eigene VM.");
    const std::string path = jstr(args, "path");
    if (path.empty()) return fail("path fehlt.");
    std::string label = jstr(args, "name");
    if (label.empty()) label = path.substr(path.find_last_of('/') == std::string::npos ? 0 : path.find_last_of('/') + 1);
    // The VM uploads to the bridge with its own token; the bridge attaches the
    // file to this bot's current message.
    const std::string script = "set -e\nf=$(readlink -f -- " + shell_quote(path) + ")\ntest -f \"$f\"\n" +
                               "curl -fsS --max-time 120 -X POST --data-binary @\"$f\" " +
                               shell_quote(ctx.guests.bridge("/ingest?token=" + ctx.guests.token(vm) + "&name=" + url_encode(label)));
    const auto r = ctx.guests.exec(vm, script, 150, ctx.cancel, {});
    if (r.cancelled) return {"abgebrochen (Stop)", false};
    if (r.code != 0) return fail("Teilen fehlgeschlagen (Datei vorhanden und kleiner als 64 MB?): " + clip(trim(r.out), 300));
    return {"Datei im Chat gepostet: " + label, true};
  }
  if (name == "web_search") return web_search(ctx, jstr(args, "query"));
  if (name == "read_image") return read_image(ctx, jstr(args, "name"));
  if (name == "remember") {
    const std::string fact = clip(trim(jstr(args, "fact")), 500);
    if (fact.empty()) return fail("fact fehlt.");
    bool duplicate = false;
    ctx.room.update_bot(jstr(ctx.bot, "id"), [&](Val &b) {
      Val &mem = b["memory"];
      if (!mem.isArr()) mem = Val::array();
      for (auto &m : mem.asArr())
        if (jstr(m, "text") == fact) duplicate = true;
      if (duplicate) return;
      Val entry = Val::object();
      entry["ts"] = (double)now_s();
      entry["text"] = fact;
      mem.push(entry);
      while (mem.arr->size() > 60) mem.arr->erase(mem.arr->begin());
    });
    return {duplicate ? "Schon gemerkt." : "Gemerkt.", true};
  }
  if (name == "skill") {
    const std::string action = jstr(args, "action"), wanted = trim(jstr(args, "name"));
    const Val all = ctx.room.skills();
    if (action == "list") {
      if (all.asArr().empty()) return {"Noch kein Skill gespeichert.", true};
      std::string out;
      for (auto &s : all.asArr()) out += "- " + jstr(s, "name") + ": " + clip(jstr(s, "when"), 180, "…") + "\n";
      return {out, true};
    }
    if (action == "read") {
      for (auto &s : all.asArr())
        if (lower(jstr(s, "name")) == lower(wanted))
          return {"Skill " + jstr(s, "name") + "\nWann: " + jstr(s, "when") + "\nSchritte: " + jstr(s, "steps") + "\nPrüfen: " + jstr(s, "verify") +
                      "\nFreigabe: " + jstr(s, "approval"), true};
      return fail("Diesen Skill gibt es nicht (skill mit action list zeigt alle).");
    }
    if (action != "save") return fail("action ist list, read oder save.");
    Val skill = Val::object();
    for (const char *key : {"name", "when", "steps", "verify", "approval"}) skill[key] = jstr(args, key);
    skill["by"] = jstr(ctx.bot, "id");
    const std::string why = ctx.room.save_skill(skill);
    return why.empty() ? Result{"Skill gespeichert: " + wanted + ". Er beschreibt Arbeit und erlaubt nichts: Freigaben gelten wie immer.", true} : fail(why);
  }
  if (name == "backup") {
    if (jstr(args, "action") == "start" && jstr(args, "scope") == "system") {
      const std::string why = backup::start(ctx.guests, true);
      if (!why.empty()) return fail(why);
      return {"Die Sicherung des Gesamtsystems läuft im Hintergrund (Betriebssystem, Dienste, jede Bot-VM, alle Daten; Modelle nach "
              "ihrem Verzeichnis). Sie dauert eine Stunde oder länger; mit action status siehst du später, wie sie ausging.", true};
    }
    if (jstr(args, "action") == "start") {
      const std::string why = backup::start(ctx.guests);
      if (!why.empty()) return fail(why);
      return told("Die Sicherung läuft im Hintergrund: Raum, Gitea und Konfiguration (restic, etwa eine Minute) und jede Bot-VM "
                  "(einige Minuten je VM; die VMs laufen dabei weiter). Sag Chris, dass sie läuft; mit action status siehst du später, wie sie ausging.",
                  "Sicherung läuft im Hintergrund: Raum, Gitea, Konfiguration und jede Bot-VM.");
    }
    return {backup::report(ctx.room, ctx.guests), true};
  }
  if (name == "image_generate") {
    if (!ctx.imagine) return fail("Bilder malen ist hier nicht eingerichtet.");
    const std::string shape = jstr(args, "shape", "square");
    const int w = shape == "wide" ? 1344 : shape == "tall" ? 768 : 1024, h = shape == "wide" ? 768 : shape == "tall" ? 1344 : 1024;
    std::string error;
    const std::string id = ctx.imagine(jstr(args, "prompt"), w, h, jstr(ctx.bot, "id"), error, "");
    if (id.empty()) return fail(error.empty() ? "Das Bild wurde nicht in Auftrag gegeben." : error);
    return told("Das Bild wird gemalt (FLUX.2 klein auf der MI50, meist unter einer Minute, hinter laufenden 3D-Aufträgen). "
                "Es erscheint im Chat als eigene Nachricht; warte nicht darauf und beschreibe es nicht, bevor du es gesehen hast.",
                "Bild in Auftrag gegeben: FLUX.2 klein malt es auf der MI50, meist in unter einer Minute. Es erscheint als eigene Nachricht.");
  }
  if (name == "photo_to_3d") {
    if (!ctx.model) return fail("Foto zu 3D ist hier nicht eingerichtet.");
    std::string error;
    const std::string id = ctx.model(jstr(args, "image"), jstr(args, "quality", "normal"), error);
    if (id.empty()) return fail(error.empty() ? "Das Modell wurde nicht in Auftrag gegeben." : error);
    return told("Das 3D-Modell wird gemacht (auf der MI50, einige Minuten, hinter anderen Aufträgen der Grafikkarte). "
                "Es erscheint im Chat als eigene Nachricht; danach kann scene_3d es animieren. Warte nicht darauf.",
                "3D-Modell in Auftrag gegeben: Es entsteht auf der MI50 in einigen Minuten und erscheint als eigene Nachricht.");
  }
  if (name == "video_generate") {
    if (!ctx.film) return fail("Videos sind hier nicht eingerichtet.");
    std::string error;
    if (const std::string from = trim(jstr(args, "continue")); !from.empty()) {
      if (!ctx.extend) return fail("Videos fortsetzen ist hier nicht eingerichtet.");
      const std::string id = ctx.extend(from == "newest" ? "" : from, jstr(args, "prompt"), jstr(ctx.bot, "id"), error,
                                        jnum(args, "seconds", 5) < 10 ? 5 : 10);
      if (id.empty()) return fail(error.empty() ? "Das Video wurde nicht fortgesetzt." : error);
      return told("Das Video wird fortgesetzt (HyperFlow H3 Flash auf der MI50, einige Minuten, hinter anderen Aufträgen der Grafikkarte): "
                  "der neue Teil beginnt mit seinem letzten Bild, und das ganze Video erscheint als neue Nachricht. Warte nicht darauf.",
                  "Video wird fortgesetzt: HyperFlow H3 Flash macht auf der MI50 in einigen Minuten den neuen Teil ab dem letzten Bild. Das ganze Video erscheint als neue Nachricht.");
    }
    const std::string id = ctx.film(trim(jstr(args, "image")), jstr(args, "prompt"), jstr(ctx.bot, "id"), error,
                                    jnum(args, "seconds", 5) < 10 ? 5 : 10, jstr(args, "as") == "reference" ? "ref" : "first");
    if (id.empty()) return fail(error.empty() ? "Das Video wurde nicht in Auftrag gegeben." : error);
    return told("Das Video mit Ton wird gemacht (HyperFlow H3 Flash auf der MI50, einige Minuten, hinter anderen Aufträgen der "
                "Grafikkarte); es ist als KI-generiert gekennzeichnet. Es erscheint im Chat als eigene Nachricht; warte nicht darauf und "
                "beschreibe es nicht, bevor es da ist.",
                "Video mit Ton in Auftrag gegeben: HyperFlow H3 Flash macht es auf der MI50 in einigen Minuten. Es erscheint als eigene Nachricht, gekennzeichnet als KI-generiert.");
  }
  if (name == "models_3d" || name == "scene_3d") {
    if (!ctx.scenes) return fail("3D-Szenen sind hier nicht eingerichtet.");
    if (name == "models_3d") return {ctx.scenes->models_text(ctx.cancel), true};
    // One scene per request: a bot that is not content with its scene says so
    // and lets Chris decide, instead of filling the chat with versions. When
    // Chris writes again while the bot is still at work, that is a new
    // request: he may well want another version right away.
    Val own;
    if (ctx.room.get(ctx.message_id, own))
      if (const Val *parts = own.find("parts"); parts && parts->isArr())
        for (size_t i = ctx.asked_at; i < parts->asArr().size(); ++i) {
          const Val &p = parts->asArr()[i];
          if (jstr(p, "tool") == "scene_3d" && jstr(p, "state") == "ok")
            return told("Fehler: Auf diese Bitte hin hast du schon eine Szene gebaut; sie steht im Chat. Sag Chris, was sie zeigt und was daran noch nicht passt. "
                        "Eine neue Fassung baust du erst, wenn er sie möchte.",
                        "Zu dieser Bitte steht schon eine Szene im Chat; eine neue Fassung gibt es, wenn du sie möchtest.", false, true);
        }
    bool ok = false;
    const std::string text = ctx.scenes->start(args, jstr(ctx.bot, "id"), ok, ctx.cancel);
    return ok ? Result{text, true} : fail(text);
  }
  return fail("Unbekanntes Werkzeug: " + name);
}

} // namespace mag::tools
