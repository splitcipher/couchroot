/* Pure job admission and terminal-state rules, independently host-testable.
 * Original Couchroot code. SPDX-License-Identifier: 0BSD */
#ifndef COUCHROOT_NATIVE_JOB_POLICY_H
#define COUCHROOT_NATIVE_JOB_POLICY_H
#include <string.h>

static int job_terminal(const char *state) {
  return !strcmp(state, "completed") || !strcmp(state, "cancelled") ||
         !strcmp(state, "timed_out") || !strcmp(state, "interrupted");
}

/* Match managed IsNullOrWhiteSpace for a UTF-8 command. JSON has already
 * rejected embedded NUL. Any non-whitespace byte sequence is a command. */
static int job_command_nonblank(const char *command) {
  if (!command)
    return 0;
  const unsigned char *p = (const unsigned char *)command;
  while (*p) {
    if (*p == ' ' || (*p >= 9 && *p <= 13)) {
      p++;
      continue;
    }
    if (p[0] == 0xc2 && (p[1] == 0x85 || p[1] == 0xa0)) {
      p += 2;
      continue;
    }
    if (p[0] == 0xe1 && p[1] == 0x9a && p[2] == 0x80) {
      p += 3;
      continue;
    }
    if (p[0] == 0xe2 && p[1] == 0x80 &&
        ((p[2] >= 0x80 && p[2] <= 0x8a) || p[2] == 0xa8 || p[2] == 0xa9 ||
         p[2] == 0xaf)) {
      p += 3;
      continue;
    }
    if (p[0] == 0xe2 && p[1] == 0x81 && p[2] == 0x9f) {
      p += 3;
      continue;
    }
    if (p[0] == 0xe3 && p[1] == 0x80 && p[2] == 0x80) {
      p += 3;
      continue;
    }
    return 1;
  }
  return 0;
}

static int job_valid_id(const char *id) {
  if (!id || strlen(id) < 16 || strlen(id) > 64)
    return 0;
  for (const unsigned char *p = (const unsigned char *)id; *p; p++)
    if (!((*p >= 'a' && *p <= 'z') || (*p >= 'A' && *p <= 'Z') ||
          (*p >= '0' && *p <= '9') || *p == '-'))
      return 0;
  return 1;
}
#endif
