/* Fast host-only checks for pure native policy; no worker or TV required. */
#define _POSIX_C_SOURCE 200809L
#include <assert.h>
#include <string.h>
#include "job-policy.h"
#include "path-policy.h"

int main(void) {
  const char *terminal[] = {"completed", "cancelled", "timed_out", "interrupted"};
  for (unsigned i = 0; i < sizeof terminal / sizeof *terminal; i++)
    assert(job_terminal(terminal[i]));
  assert(!job_terminal("running"));
  assert(!job_terminal("unknown"));

  assert(job_valid_id("native-job-00001"));
  assert(!job_valid_id("short"));
  assert(!job_valid_id("native_job_0001"));
  assert(!job_valid_id("native/job/0001"));
  assert(!job_valid_id(NULL));
  char id[65];
  memset(id, 'a', 64);
  id[64] = 0;
  assert(job_valid_id(id));
  char overlong[66];
  memset(overlong, 'a', 65);
  overlong[65] = 0;
  assert(!job_valid_id(overlong));

  assert(!job_command_nonblank(NULL));
  assert(!job_command_nonblank(""));
  assert(!job_command_nonblank(" \t\r\n"));
  assert(!job_command_nonblank("\xc2\xa0\xe1\x9a\x80\xe2\x80\x88\xe2\x81\x9f\xe3\x80\x80"));
  assert(job_command_nonblank(" : "));
  assert(job_command_nonblank("\xc2\xa0:\xe3\x80\x80"));
  assert(job_command_nonblank("\xe2\x80"));

  assert(canonical_file("/opt/couchroot/file"));
  assert(!canonical_file(NULL));
  assert(!canonical_file("/"));
  assert(!canonical_file("relative"));
  assert(!canonical_file("/opt//file"));
  assert(!canonical_file("/opt/./file"));
  assert(!canonical_file("/opt/../file"));
  assert(!canonical_file("/opt/file/"));
  char component[300] = "/";
  memset(component + 1, 'x', 255);
  assert(canonical_file(component));
  component[256] = 'x';
  assert(!canonical_file(component));

  assert(path_below("/opt/couchroot/file", "/opt/couchroot"));
  assert(!path_below("/opt/couchroot", "/opt/couchroot"));
  assert(!path_below("/opt/couchroot/", "/opt/couchroot"));
  assert(!path_below("/opt/couchroot-other/file", "/opt/couchroot"));
  return 0;
}
