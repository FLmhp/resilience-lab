/*
 * P05: 100 absolute 10 ms releases under CLOCK_MONOTONIC.
 *
 *   timing_probe idle      no background work
 *   timing_probe ordinary  one forked child performs 50 cycles of 20 ms,
 *                          each followed by exactly one stat(".")
 *
 * A release whose absolute deadline is already a whole period late is
 * counted as skipped; it is never caught up.  EINTR keeps the same
 * absolute deadline.  Jitter is reported, never thresholded.
 */
#include <errno.h>
#include <inttypes.h>
#include <stdint.h>
#include <signal.h>
#include <stdio.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#define PERIOD_NS ((int64_t)10000000)
#define CYCLES 100
#define WORKER_CYCLES 50
#define WORKER_PERIOD_NS ((int64_t)20000000)

struct worker_report {
    uint32_t executions;
    uint32_t stat_failures;
};

static int64_t monotonic_ns(void)
{
    struct timespec ts;

    if (clock_gettime(CLOCK_MONOTONIC, &ts) != 0) {
        return -1;
    }
    return (int64_t)ts.tv_sec * 1000000000LL + (int64_t)ts.tv_nsec;
}

static int sleep_until(int64_t deadline_ns)
{
    struct timespec deadline;
    int rc;

    deadline.tv_sec = (time_t)(deadline_ns / 1000000000LL);
    deadline.tv_nsec = (long)(deadline_ns % 1000000000LL);
    do {
        rc = clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &deadline, NULL);
    } while (rc == EINTR);
    return rc;
}

static pid_t start_worker(const int worker_pipe[2])
{
    pid_t pid = fork();

    if (pid != 0) {
        return pid;
    }

    close(worker_pipe[0]);
    const int write_fd = worker_pipe[1];
    alarm(8);
    struct worker_report report = {0, 0};
    int64_t start = monotonic_ns();

    if (start < 0) {
        _exit(2);
    }

    for (int i = 1; i <= WORKER_CYCLES; ++i) {
        int64_t deadline = start + (int64_t)i * WORKER_PERIOD_NS;
        struct stat st;

        if (sleep_until(deadline) != 0) {
            _exit(2);
        }
        if (stat(".", &st) == 0) {
            report.executions++;
        } else {
            report.stat_failures++;
        }
    }

    const unsigned char *p = (const unsigned char *)&report;
    size_t left = sizeof report;
    while (left > 0) {
        ssize_t n = write(write_fd, p, left);
        if (n <= 0) {
            if (n < 0 && errno == EINTR) {
                continue;
            }
            _exit(2);
        }
        p += (size_t)n;
        left -= (size_t)n;
    }
    close(write_fd);
    _exit(report.stat_failures == 0 ? 0 : 1);
}

static pid_t reap_worker(pid_t worker, int *status)
{
    pid_t waited;
    do {
        waited = waitpid(worker, status, 0);
    } while (waited < 0 && errno == EINTR);
    return waited;
}

int main(int argc, char **argv)
{
    int ordinary;
    int completed = 0;
    int skipped = 0;
    int samples = 0;
    int monotonic = 1;
    int64_t jitter_min = INT64_MAX;
    int64_t jitter_max = INT64_MIN;
    long double jitter_sum = 0.0L;
    int64_t previous_wake = INT64_MIN;

    int worker_pipe[2] = {-1, -1};
    pid_t worker = -1;
    int worker_exited = 0;
    int worker_status = -1;
    struct worker_report report = {0, 0};
    size_t report_used = 0;

    alarm(8);

    if (argc != 2) {
        fprintf(stderr, "usage: timing_probe idle|ordinary\n");
        return 64;
    }
    if (strcmp(argv[1], "idle") == 0) {
        ordinary = 0;
    } else if (strcmp(argv[1], "ordinary") == 0) {
        ordinary = 1;
    } else {
        fprintf(stderr, "usage: timing_probe idle|ordinary\n");
        return 64;
    }

    if (ordinary) {
        if (pipe(worker_pipe) != 0) {
            perror("P05 pipe");
            return 2;
        }
        worker = start_worker(worker_pipe);
        if (worker < 0) {
            perror("P05 fork");
            close(worker_pipe[0]);
            close(worker_pipe[1]);
            return 2;
        }
        close(worker_pipe[1]);
    }

    int64_t start = monotonic_ns();
    if (start < 0) {
        perror("P05 clock_gettime");
        goto sampling_failed;
    }

    for (int i = 1; i <= CYCLES; ++i) {
        int64_t deadline = start + (int64_t)i * PERIOD_NS;
        int64_t now = monotonic_ns();

        if (now < 0) {
            perror("P05 clock_gettime");
            goto sampling_failed;
        }
        if (now < previous_wake) {
            monotonic = 0;
        }
        previous_wake = now;
        if (now >= deadline + PERIOD_NS) {
            skipped++;
            continue;
        }
        int rc = sleep_until(deadline);
        if (rc != 0) {
            fprintf(stderr, "P05 clock_nanosleep rc=%d\n", rc);
            goto sampling_failed;
        }

        int64_t wake = monotonic_ns();
        if (wake < 0) {
            perror("P05 clock_gettime");
            goto sampling_failed;
        }
        if (wake < previous_wake) {
            monotonic = 0;
        }
        previous_wake = wake;
        if (wake >= deadline + PERIOD_NS) {
            skipped++;
            continue;
        }
        int64_t jitter = wake - deadline;

        if (jitter < jitter_min) {
            jitter_min = jitter;
        }
        if (jitter > jitter_max) {
            jitter_max = jitter;
        }
        jitter_sum += (long double)jitter;
        samples++;
        completed++;
    }

    if (ordinary) {
        int status = 0;
        if (reap_worker(worker, &status) != worker) {
            perror("P05 waitpid");
            close(worker_pipe[0]);
            return 2;
        }
        if (WIFEXITED(status)) {
            worker_exited = 1;
            worker_status = WEXITSTATUS(status);
        }

        while (report_used < sizeof report) {
            ssize_t n = read(worker_pipe[0],
                             (unsigned char *)&report + report_used,
                             sizeof report - report_used);
            if (n > 0) {
                report_used += (size_t)n;
            } else if (n < 0 && errno == EINTR) {
                continue;
            } else {
                break;
            }
        }
        close(worker_pipe[0]);
    }

    printf("P05 mode=%s expected=%d completed=%d skipped=%d samples=%d\n",
           ordinary ? "ordinary" : "idle", CYCLES, completed, skipped,
           samples);
    if (samples > 0) {
        printf("P05 jitter_ns min=%" PRId64 " max=%" PRId64
               " mean=%.3Lf\n",
               jitter_min, jitter_max, jitter_sum / (long double)samples);
    } else {
        printf("P05 jitter_ns min=none max=none mean=none\n");
    }
    printf("P05 monotonic=%s\n", monotonic ? "yes" : "no");

    int ok = (completed + skipped == CYCLES) && (samples > 0) && monotonic;

    if (ordinary) {
        int worker_ok = worker_exited && worker_status == 0 &&
                        report_used == sizeof report &&
                        report.executions == WORKER_CYCLES &&
                        report.stat_failures == 0;
        printf("P05 worker expected=%d executions=%" PRIu32
               " stat_failures=%" PRIu32 " exited=%s exit_status=%d\n",
               WORKER_CYCLES, report.executions, report.stat_failures,
               worker_exited ? "yes" : "no", worker_status);
        ok = ok && worker_ok;
    }

    printf("P05 result=%s\n", ok ? "PASS" : "FAIL");
    return ok ? 0 : 2;

sampling_failed:
    if (worker > 0) {
        int status;
        if (kill(worker, SIGTERM) != 0 && errno != ESRCH) {
            perror("P05 stop worker");
        }
        if (reap_worker(worker, &status) != worker) {
            perror("P05 reap worker");
        }
        close(worker_pipe[0]);
    }
    return 2;
}
