#pragma once
// Bot Gitea accounts (magbot). A removed bot's account and repos are never
// deleted; they are locked with an unknown password and reused on re-add.
#include "common.hpp"

// Lock: the only credential (inside the archived VM disk) stops working.
inline bool gitea_lock(const std::string &username) {
  return !mag::run({"/usr/local/sbin/mag-gitea-bot-auth", "lock", username}, 60).code;
}
