/* Fast host-side fixture for s90d_recovery_test.py; never shipped to a TV. */
#define _POSIX_C_SOURCE 200809L
#define _DARWIN_C_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#ifdef __APPLE__
#define ACCESS_TIME(info) (info).st_atimespec
#define MODIFY_TIME(info) (info).st_mtimespec
#else
#define ACCESS_TIME(info) (info).st_atim
#define MODIFY_TIME(info) (info).st_mtim
#endif

typedef struct {
    uint32_t h[8];
    uint64_t bits;
    unsigned char block[64];
    size_t used;
} Sha256;

static const uint32_t round_constants[64] = {
    0x428a2f98,0x71374491,0xb5c0fbcf,0xe9b5dba5,0x3956c25b,0x59f111f1,0x923f82a4,0xab1c5ed5,
    0xd807aa98,0x12835b01,0x243185be,0x550c7dc3,0x72be5d74,0x80deb1fe,0x9bdc06a7,0xc19bf174,
    0xe49b69c1,0xefbe4786,0x0fc19dc6,0x240ca1cc,0x2de92c6f,0x4a7484aa,0x5cb0a9dc,0x76f988da,
    0x983e5152,0xa831c66d,0xb00327c8,0xbf597fc7,0xc6e00bf3,0xd5a79147,0x06ca6351,0x14292967,
    0x27b70a85,0x2e1b2138,0x4d2c6dfc,0x53380d13,0x650a7354,0x766a0abb,0x81c2c92e,0x92722c85,
    0xa2bfe8a1,0xa81a664b,0xc24b8b70,0xc76c51a3,0xd192e819,0xd6990624,0xf40e3585,0x106aa070,
    0x19a4c116,0x1e376c08,0x2748774c,0x34b0bcb5,0x391c0cb3,0x4ed8aa4a,0x5b9cca4f,0x682e6ff3,
    0x748f82ee,0x78a5636f,0x84c87814,0x8cc70208,0x90befffa,0xa4506ceb,0xbef9a3f7,0xc67178f2
};

static uint32_t rotate(uint32_t value, unsigned bits) {
    return value >> bits | value << (32 - bits);
}

static void compress(Sha256 *ctx, const unsigned char *block) {
    uint32_t w[64], a, b, c, d, e, f, g, h;
    for (int i = 0; i < 16; i++)
        w[i] = (uint32_t)block[i * 4] << 24 | (uint32_t)block[i * 4 + 1] << 16 |
               (uint32_t)block[i * 4 + 2] << 8 | block[i * 4 + 3];
    for (int i = 16; i < 64; i++) {
        uint32_t s0 = rotate(w[i - 15], 7) ^ rotate(w[i - 15], 18) ^ (w[i - 15] >> 3);
        uint32_t s1 = rotate(w[i - 2], 17) ^ rotate(w[i - 2], 19) ^ (w[i - 2] >> 10);
        w[i] = w[i - 16] + s0 + w[i - 7] + s1;
    }
    a=ctx->h[0]; b=ctx->h[1]; c=ctx->h[2]; d=ctx->h[3];
    e=ctx->h[4]; f=ctx->h[5]; g=ctx->h[6]; h=ctx->h[7];
    for (int i = 0; i < 64; i++) {
        uint32_t s1 = rotate(e, 6) ^ rotate(e, 11) ^ rotate(e, 25);
        uint32_t choose = (e & f) ^ (~e & g);
        uint32_t first = h + s1 + choose + round_constants[i] + w[i];
        uint32_t s0 = rotate(a, 2) ^ rotate(a, 13) ^ rotate(a, 22);
        uint32_t majority = (a & b) ^ (a & c) ^ (b & c);
        uint32_t second = s0 + majority;
        h=g; g=f; f=e; e=d+first; d=c; c=b; b=a; a=first+second;
    }
    ctx->h[0]+=a; ctx->h[1]+=b; ctx->h[2]+=c; ctx->h[3]+=d;
    ctx->h[4]+=e; ctx->h[5]+=f; ctx->h[6]+=g; ctx->h[7]+=h;
}

static void init_sha256(Sha256 *ctx) {
    static const uint32_t initial[8] = {
        0x6a09e667,0xbb67ae85,0x3c6ef372,0xa54ff53a,
        0x510e527f,0x9b05688c,0x1f83d9ab,0x5be0cd19
    };
    memcpy(ctx->h, initial, sizeof(initial));
    ctx->bits = 0;
    ctx->used = 0;
}

static void update_sha256(Sha256 *ctx, const unsigned char *data, size_t length) {
    ctx->bits += (uint64_t)length * 8;
    while (length) {
        size_t amount = 64 - ctx->used;
        if (amount > length) amount = length;
        memcpy(ctx->block + ctx->used, data, amount);
        ctx->used += amount; data += amount; length -= amount;
        if (ctx->used == 64) {
            compress(ctx, ctx->block);
            ctx->used = 0;
        }
    }
}

static void finish_sha256(Sha256 *ctx, unsigned char digest[32]) {
    uint64_t bits = ctx->bits;
    unsigned char padding[72] = {0x80};
    size_t padding_length = ctx->used < 56 ? 56 - ctx->used : 120 - ctx->used;
    update_sha256(ctx, padding, padding_length);
    for (int i = 7; i >= 0; i--) {
        padding[7 - i] = (unsigned char)(bits >> (i * 8));
        update_sha256(ctx, padding + 7 - i, 1);
    }
    for (int i = 0; i < 8; i++)
        for (int j = 0; j < 4; j++)
            digest[i * 4 + j] = (unsigned char)(ctx->h[i] >> (24 - j * 8));
}

static int hash_file(const char *path) {
    int fd = open(path, O_RDONLY);
    if (fd < 0) return -1;
    Sha256 ctx;
    unsigned char buffer[65536], digest[32];
    init_sha256(&ctx);
    ssize_t count;
    while ((count = read(fd, buffer, sizeof(buffer))) > 0)
        update_sha256(&ctx, buffer, (size_t)count);
    int saved = errno;
    if (close(fd) && count == 0) count = -1;
    errno = saved;
    if (count < 0) return -1;
    finish_sha256(&ctx, digest);
    for (int i = 0; i < 32; i++) printf("%02x", digest[i]);
    printf("  %s\n", path);
    return 0;
}

static int copy_file(const char *source, const char *destination) {
    int input = open(source, O_RDONLY);
    if (input < 0) return -1;
    struct stat info;
    if (fstat(input, &info)) return -1;
    int output = open(destination, O_WRONLY | O_CREAT | O_TRUNC, info.st_mode & 07777);
    if (output < 0) return -1;
    unsigned char buffer[65536];
    ssize_t count;
    int result = 0;
    while ((count = read(input, buffer, sizeof(buffer))) > 0) {
        ssize_t offset = 0;
        while (offset < count) {
            ssize_t written = write(output, buffer + offset, (size_t)(count - offset));
            if (written <= 0) { result = -1; break; }
            offset += written;
        }
        if (result) break;
    }
    if (count < 0 || fchmod(output, info.st_mode & 07777) ||
        futimens(output, (struct timespec[2]){ACCESS_TIME(info), MODIFY_TIME(info)}))
        result = -1;
    if (close(input) || close(output)) result = -1;
    return result;
}

int main(int argc, char **argv) {
    const char *name = strrchr(argv[0], '/');
    name = name ? name + 1 : argv[0];
    int result = 2;
    if (!strcmp(name, "sha256sum") && argc == 2)
        result = hash_file(argv[1]);
    else if (!strcmp(name, "cp") && argc == 4 && !strcmp(argv[1], "--preserve=all"))
        result = copy_file(argv[2], argv[3]);
    else if (!strcmp(name, "stat") && argc == 4 && !strcmp(argv[1], "-c")) {
        struct stat info;
        if (stat(argv[3], &info)) result = -1;
        else {
            printf("%u:%u:%o:%llu\n", (unsigned)info.st_uid, (unsigned)info.st_gid,
                   (unsigned)(info.st_mode & 07777), (unsigned long long)info.st_nlink);
            result = 0;
        }
    } else if (!strcmp(name, "chsmack") && argc == 2) {
        printf("%s access=\"User\"\n", argv[1]);
        result = 0;
    } else if (!strcmp(name, "systemctl") && argc == 2 && !strcmp(argv[1], "daemon-reload")) {
        FILE *log = fopen(getenv("RELOAD_LOG"), "a");
        if (!log) return 1;
        fputs("reload\n", log);
        const char *failure = getenv("FAIL_RELOAD");
        result = fclose(log) ? -1 : failure ? atoi(failure) : 0;
    }
    if (result < 0) {
        perror(name);
        return 1;
    }
    return result;
}
