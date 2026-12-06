/*
 * P06: read the thread's scheduling policy and priority, request a real
 * non-highest SCHED_FIFO priority, compare the read-back, then immediately
 * restore the original policy and complete parameter.
 *
 * Permission failures for the elevation are reported as BLOCKED (exit 3);
 * other scheduling errors are FAIL (exit 2).
 */
#include <errno.h>
#include <pthread.h>
#include <sched.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>

static const char *policy_name(int policy)
{
    switch (policy) {
    case SCHED_FIFO:
        return "SCHED_FIFO";
    case SCHED_RR:
        return "SCHED_RR";
    case SCHED_OTHER:
        return "SCHED_OTHER";
    default:
        return "UNKNOWN_POLICY";
    }
}

int main(void)
{
    pthread_t self = pthread_self();
    int orig_policy = 0;
    struct sched_param orig_param = {0};
    struct sched_param requested = {0};
    struct sched_param after = {0};
    struct sched_param restored = {0};
    int read_policy = -1;
    int restored_policy = -1;
    int rc;
    int min_prio;
    int max_prio;
    int requested_prio;

    alarm(8);

    rc = pthread_getschedparam(self, &orig_policy, &orig_param);
    if (rc != 0) {
        printf("P06 original_read_rc=%d error=%s\n", rc, strerror(rc));
        printf("P06 rt_priority=FAIL\n");
        printf("P06 result=FAIL\n");
        return 2;
    }
    printf("P06 original policy=%s priority=%d\n",
           policy_name(orig_policy), orig_param.sched_priority);

    min_prio = sched_get_priority_min(SCHED_FIFO);
    max_prio = sched_get_priority_max(SCHED_FIFO);
    if (min_prio == -1 || max_prio == -1) {
        printf("P06 range_min=%d range_max=%d error=%s\n", min_prio,
               max_prio, strerror(errno));
        printf("P06 rt_priority=FAIL\n");
        printf("P06 result=FAIL\n");
        return 2;
    }
    printf("P06 range policy=SCHED_FIFO min=%d max=%d\n", min_prio, max_prio);

    if (max_prio <= min_prio) {
        printf("P06 requested=none reason=no_non_highest_value\n");
        printf("P06 rt_priority=BLOCKED\n");
        printf("P06 result=BLOCKED\n");
        return 3;
    }

    requested_prio = max_prio - 1;
    if (requested_prio > 10) {
        requested_prio = 10;
    }
    if (requested_prio > orig_param.sched_priority) {
        requested_prio = orig_param.sched_priority;
    }
    if (requested_prio < min_prio) {
        requested_prio = min_prio;
    }

    requested = orig_param;
    requested.sched_priority = requested_prio;
    printf("P06 requested policy=SCHED_FIFO priority=%d\n", requested_prio);

    const int set_rc = pthread_setschedparam(self, SCHED_FIFO, &requested);

    int read_rc = -1;
    if (set_rc == 0) {
        read_rc = pthread_getschedparam(self, &read_policy, &after);
    }

    int restore_rc = 0;
    int restored_read_rc = -1;
    if (set_rc == 0) {
        restore_rc = pthread_setschedparam(self, orig_policy, &orig_param);
        if (restore_rc == 0) {
            restored_read_rc =
                pthread_getschedparam(self, &restored_policy, &restored);
        }
    }

    printf("P06 pthread_setschedparam_rc=%d\n", set_rc);

    if (set_rc != 0) {
        printf("P06 error=%s\n", strerror(set_rc));
        if (set_rc == EPERM || set_rc == EACCES) {
            printf("P06 rt_priority=BLOCKED\n");
            printf("P06 result=BLOCKED\n");
            return 3;
        }
        printf("P06 rt_priority=FAIL\n");
        printf("P06 result=FAIL\n");
        return 2;
    }

    const int set_match = read_rc == 0 && read_policy == SCHED_FIFO &&
                          after.sched_priority == requested_prio;
    if (read_rc == 0) {
        printf("P06 readback_read_rc=0 policy=%s priority=%d "
               "requested_match=%s\n",
               policy_name(read_policy), after.sched_priority,
               set_match ? "yes" : "no");
    } else {
        printf("P06 readback_read_rc=%d policy=unavailable priority=unavailable "
               "requested_match=no\n",
               read_rc);
    }

    const int restore_match = restore_rc == 0 && restored_read_rc == 0 &&
                              restored_policy == orig_policy &&
                              restored.sched_priority ==
                                  orig_param.sched_priority;
    if (restored_read_rc == 0) {
        printf("P06 pthread_setschedparam_restore_rc=%d read_rc=0 policy=%s "
               "priority=%d original_match=%s\n",
               restore_rc, policy_name(restored_policy),
               restored.sched_priority, restore_match ? "yes" : "no");
    } else {
        printf("P06 pthread_setschedparam_restore_rc=%d read_rc=%d "
               "policy=unavailable priority=unavailable original_match=no\n",
               restore_rc, restored_read_rc);
    }

    const int ok = set_match && restore_match;
    printf("P06 rt_priority=%s\n", ok ? "PASS" : "FAIL");
    printf("P06 result=%s\n", ok ? "PASS" : "FAIL");
    return ok ? 0 : 2;
}
