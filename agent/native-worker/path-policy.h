/* Pure pathname syntax rules, independently host-testable.
 * Original Couchroot code. SPDX-License-Identifier: 0BSD */
#ifndef COUCHROOT_NATIVE_PATH_POLICY_H
#define COUCHROOT_NATIVE_PATH_POLICY_H
#include <limits.h>
#include <string.h>

static int path_below(const char *path, const char *base) {
  size_t n = strlen(base);
  return !strncmp(path, base, n) && path[n] == '/' && path[n + 1];
}

static int canonical_file(const char *path) {
  if (!path || path[0] != '/' || strlen(path) >= PATH_MAX || !path[1])
    return 0;
  for (const char *p = path + 1; *p;) {
    const char *end = strchr(p, '/');
    size_t n = end ? (size_t)(end - p) : strlen(p);
    if (!n || n > 255 || (n == 1 && *p == '.') ||
        (n == 2 && p[0] == '.' && p[1] == '.') || (end && !end[1]))
      return 0;
    p += n + (end != NULL);
  }
  return 1;
}
#endif
