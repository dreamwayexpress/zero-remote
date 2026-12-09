/*
 * pwm_ir_send.c - Hardware PWM0 38 kHz IR transmitter for Raspberry Pi CM0 / CardputerZero
 *
 * Workaround for Linux 6.18 pwm-ir-tx kernel bug (raspberrypi/linux#7678).
 * Uses BCM2835 hardware PWM0 (/sys/class/pwm/pwmchip0/pwm0) for a jitter-free
 * 38 kHz carrier, with microsecond-accurate monotonic pulse/space envelope timing.
 *
 * Usage: pwm_ir_send [-c carrier_hz] [-D duty_pct] <raw_ir_file>
 */
#define _GNU_SOURCE
#include <ctype.h>
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#define PWM_DIR "/sys/class/pwm/pwmchip0/pwm0"
#define MAX_PULSES 2048

static int g_duty_fd = -1;

static void write_str_fd(int fd, const char *s, size_t len) {
    if (fd < 0) return;
    ssize_t _ = pwrite(fd, s, len, 0);
    (void)_;
}

static void cleanup_handler(int sig) {
    (void)sig;
    write_str_fd(g_duty_fd, "0\n", 2);
    _exit(128 + sig);
}

static int write_sysfs(const char *path, const char *val) {
    int fd = open(path, O_WRONLY);
    if (fd < 0) return -1;
    ssize_t n = write(fd, val, strlen(val));
    int saved = errno;
    close(fd);
    errno = saved;
    return (n < 0) ? -1 : 0;
}

static inline int64_t now_ns(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (int64_t)ts.tv_sec * 1000000000LL + ts.tv_nsec;
}

static void sleep_until_ns(int64_t target_ns) {
    int64_t cur = now_ns();
    int64_t rem = target_ns - cur;
    if (rem <= 0) return;
    /* Sleep via clock_nanosleep until 80 us before target, then spin for exact edge */
    if (rem > 100000) {
        int64_t wake_ns = target_ns - 80000;
        struct timespec ts;
        ts.tv_sec = wake_ns / 1000000000LL;
        ts.tv_nsec = wake_ns % 1000000000LL;
        clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &ts, NULL);
    }
    while (now_ns() < target_ns) {
        /* busy-wait final ~80 us for exact microsecond edge */
    }
}

int main(int argc, char **argv) {
    long carrier = 38000;
    long duty_pct = 33;
    const char *file_path = NULL;

    for (int i = 1; i < argc; i++) {
        if ((strcmp(argv[i], "-c") == 0 || strcmp(argv[i], "--carrier") == 0) && i + 1 < argc) {
            carrier = atol(argv[++i]);
        } else if ((strcmp(argv[i], "-D") == 0 || strcmp(argv[i], "--duty") == 0) && i + 1 < argc) {
            duty_pct = atol(argv[++i]);
        } else if (strcmp(argv[i], "-s") == 0 && i + 1 < argc) {
            file_path = argv[++i];
        } else if (argv[i][0] != '-') {
            file_path = argv[i];
        }
    }

    if (!file_path) {
        fprintf(stderr, "Usage: %s [-c 38000] [-D 33] [-s] <raw_ir_file>\n", argv[0]);
        return 2;
    }
    if (carrier < 20000 || carrier > 60000) carrier = 38000;
    if (duty_pct < 10 || duty_pct > 70) duty_pct = 33;

    FILE *fp = fopen(file_path, "r");
    if (!fp) {
        perror("fopen");
        return 1;
    }

    int pulses[MAX_PULSES];
    int count = 0;
    char tok[64];
    while (count < MAX_PULSES && fscanf(fp, "%63s", tok) == 1) {
        char *p = tok;
        if (*p == '+' || *p == '-') p++;
        if (!isdigit((unsigned char)*p)) continue;
        long v = atol(p);
        if (v > 0) pulses[count++] = (int)v;
    }
    fclose(fp);

    if (count < 3) {
        fprintf(stderr, "No valid IR timings in %s\n", file_path);
        return 1;
    }
    if (count % 2 == 0) count--; /* Must end on a pulse */

    long period_ns = 1000000000L / carrier;
    long on_ns = (period_ns * duty_pct) / 100L;

    char period_buf[32], on_buf[32];
    snprintf(period_buf, sizeof(period_buf), "%ld\n", period_ns);
    snprintf(on_buf, sizeof(on_buf), "%ld\n", on_ns);

    /* Configure PWM0 period & enable (idle duty=0) */
    write_sysfs(PWM_DIR "/duty_cycle", "0\n");
    if (write_sysfs(PWM_DIR "/period", period_buf) < 0) {
        perror("write pwm period");
        return 1;
    }
    write_sysfs(PWM_DIR "/enable", "1\n");

    g_duty_fd = open(PWM_DIR "/duty_cycle", O_WRONLY);
    if (g_duty_fd < 0) {
        perror("open pwm duty_cycle");
        return 1;
    }

    signal(SIGINT, cleanup_handler);
    signal(SIGTERM, cleanup_handler);

    size_t on_len = strlen(on_buf);
    int64_t t = now_ns();

    for (int i = 0; i < count; i++) {
        if ((i & 1) == 0) {
            write_str_fd(g_duty_fd, on_buf, on_len);
        } else {
            write_str_fd(g_duty_fd, "0\n", 2);
        }
        t += (int64_t)pulses[i] * 1000LL;
        sleep_until_ns(t);
    }

    /* Always turn carrier off at end */
    write_str_fd(g_duty_fd, "0\n", 2);
    close(g_duty_fd);
    g_duty_fd = -1;
    return 0;
}
