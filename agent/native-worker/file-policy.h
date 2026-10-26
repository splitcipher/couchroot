/* Production path policy. Traversal holds directory descriptors and never
 * follows symlink components. The experiment policy remains the default.
 * SPDX-License-Identifier: 0BSD */
#include "path-policy.h"
static int production_files;
static char staging_root[PATH_MAX];
static int file_path_allowed(const char *path, int upload) {
  if (!canonical_file(path))
    return 0;
  /* Keep the experiment's journals and execution views outside file writes. */
  if (path_below(path, root)) {
    const char *relative = path + strlen(root) + 1;
    if (!strncmp(relative, ".jobs", 5) && (!relative[5] || relative[5] == '/'))
      return 0;
    if (!strncmp(relative, ".views", 6) && (!relative[6] || relative[6] == '/'))
      return 0;
  }
  if (!upload)
    return strcmp(path, "/proc") && !path_below(path, "/proc") &&
           strcmp(path, "/sys") && !path_below(path, "/sys") &&
           strcmp(path, "/dev") && !path_below(path, "/dev");
  return path_below(path, root) || path_below(path, staging_root) ||
         path_below(path, "/home/owner/share/tmp/sdk_tools") ||
         path_below(path, "/opt/usr/home/owner/share/tmp/sdk_tools") ||
         path_below(path, "/opt/couchroot-agent/files");
}
/* At most two new descriptors during traversal. Only the fixed managed files
 * directory and Samsung's shared SDK staging directory may be created;
 * arbitrary parents must already exist. */
static int file_parent(const char *path, int upload, char name[256]) {
  if (!file_path_allowed(path, upload)) {
    errno = EINVAL;
    return -1;
  }
  char copy[PATH_MAX];
  strcpy(copy, path);
  char *last = strrchr(copy, '/');
  strcpy(name, last + 1);
  *last = 0;
  int current = open("/", O_RDONLY | O_DIRECTORY | O_CLOEXEC);
  if (current < 0)
    return -1;
  char walked[PATH_MAX] = "", *save;
  for (char *part = last == copy ? NULL : strtok_r(copy + 1, "/", &save); part;
       part = strtok_r(NULL, "/", &save)) {
    strcat(walked, "/");
    strcat(walked, part);
    int managed = upload && !strcmp(walked, "/opt/couchroot-agent/files");
    int sdk_staging = upload &&
                      !strcmp(walked, "/opt/usr/home/owner/share/tmp/sdk_tools");
    int created = 0;
    if ((managed || sdk_staging) && mkdirat(current, part, 0700)) {
      if (errno != EEXIST) {
        close(current);
        return -1;
      }
    } else if (managed || sdk_staging) {
      created = 1;
    }
    int next =
        openat(current, part, O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
    close(current);
    if (next < 0)
      return -1;
    current = next;
    if (managed || created) {
      struct stat st;
      /* SDK and the app service both use this directory, so only the directory
       * is shared. Uploaded files stay root-owned and private until the closed
       * Hub installer deliberately applies Samsung's package-reader mode. */
      if (fstat(current, &st) || st.st_uid ||
          fchmod(current, sdk_staging ? 0777 : 0700)) {
        close(current);
        return -1;
      }
    }
  }
  return current;
}
/* A replacement must still name the same parent that owns the staged upload.
 * A moved or symlink-substituted parent is rejected; cleanup uses the held fd.
 */
static int file_parent_unchanged(Transfer *t) {
  if (!production_files)
    return 1;
  char name[256];
  int parent = file_parent(t->path, 0, name);
  struct stat old, now;
  int same = parent >= 0 && !strcmp(name, t->name) && !fstat(t->parent, &old) &&
             !fstat(parent, &now) && old.st_dev == now.st_dev &&
             old.st_ino == now.st_ino;
  if (parent >= 0)
    close(parent);
  return same;
}
