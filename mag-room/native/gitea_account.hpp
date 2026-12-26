#pragma once
// Bot Gitea accounts (magbot): one restricted account and one organization
// per VM name.
#include "common.hpp"

// Lock: the only credential (on the VM's disk) stops working. The account
// and its repositories wait for the same bot's next VM (a reset).
inline bool gitea_lock(const std::string &username) {
  return !mag::run({"/usr/local/sbin/mag-gitea-bot-auth", "lock", username}, 60).code;
}
// Delete: the account, its organization and every repository of both, for
// good (the bot is removed). True only when they are confirmed to be gone.
inline bool gitea_delete(const std::string &username) {
  return !mag::run({"/usr/local/sbin/mag-gitea-bot-auth", "delete", username}, 300).code;
}
