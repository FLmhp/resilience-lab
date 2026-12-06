/*
 * P02-P04: native QNX IPC probes.
 *
 *   ipc_probe roundtrip      P02: forked server channel, PING/PONG
 *   ipc_probe send-timeout   P03: SEND|REPLY timer while server never receives
 *   ipc_probe reply-timeout  P03: server holds rcvid, client times out,
 *                                 late MsgReply must fail with ESRCH
 *   ipc_probe pulse          P04: MsgSendPulse with an application pulse code
 *
 * Every case forks an independent server child, passes the channel id over
 * one unidirectional pipe, and returns control over a second unidirectional
 * pipe.  Pipes are polled with a bounded two-second wait and checked for EOF
 * and short reads.  Each process has an eight-second alarm watchdog.
 *
 * Exit codes: 0 pass, 2 functional failure, 3 the requested ChannelCreate(0)
 * or ConnectAttach permission (EPERM) branch, 64 invalid argv.
 *
 * P03 uses a fixed 250 ms CLOCK_MONOTONIC timer armed immediately before
 * MsgSend.  The elapsed envelope below only proves the call really waited
 * and returned before the process watchdog; it is not a jitter metric.
 */
#include <errno.h>
#include <inttypes.h>
#include <poll.h>
#include <sched.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/neutrino.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#define MSG_MAGIC 0x524c5032u
#define REQUEST_ID 1u
#define REQUEST_VALUE 0x12345678u

#define SEND_TIMEOUT_NS ((_Uint64t)250000000)
#define RECEIVE_TIMEOUT_NS ((_Uint64t)2000000000)
#define TIMEOUT_LOWER_NS ((int64_t)200000000)
#define TIMEOUT_UPPER_NS ((int64_t)2000000000)

#define PIPE_TIMEOUT_MS 2000
#define WAIT_TIMEOUT_MS 3000
#define WATCHDOG_SECONDS 8
#define PULSE_VALUE 42L

enum mode {
    MODE_ROUNDTRIP = 1,
    MODE_SEND_TIMEOUT,
    MODE_REPLY_TIMEOUT,
    MODE_PULSE
};

enum stage {
    EV_CHANNEL = 1,
    EV_REPLY,
    EV_RECEIVED,
    EV_LATE_REPLY,
    EV_PULSE,
    EV_CLEANUP,
    EV_ERROR
};

enum operation {
    OP_NONE = 0,
    OP_CHANNEL_CREATE,
    OP_CONNECT_ATTACH,
    OP_RECEIVE,
    OP_REPLY,
    OP_TIMEOUT,
    OP_PIPE,
    OP_CHECK
};

enum message_type {
    RL_PING = 1,
    RL_PONG = 2
};

/* Fixed-width request/reply body. */
struct rl_msg {
    uint32_t magic;
    uint32_t type;
    uint32_t request_id;
    uint32_t value;
};
_Static_assert(sizeof(struct rl_msg) == 16, "rl_msg must stay fixed width");

/* Child-to-parent event, carried as one fixed record over a pipe. */
struct rl_event {
    uint32_t stage;
    int32_t pid;
    int32_t op;
    int32_t err;
    int32_t chid;
    int32_t src_pid;
    int32_t code;
    int32_t sival_int;
    int32_t reply_rc;
    int32_t reply_err;
    int64_t rcvid;
    uint32_t msglen;
    uint32_t reserved;
};

struct harness {
    int mode;
    pid_t server_pid;
    int ctl_fd;
    int evt_fd;
    int coid;
    int reaped;
    int status;
    int detach_rc;
    int detach_err;
    int wait_result;
    int killed;
};

static const char *err_name(int err)
{
    switch (err) {
    case 0: return "OK";
    case EPERM: return "EPERM";
    case ETIMEDOUT: return "ETIMEDOUT";
    case ESRCH: return "ESRCH";
    case EINVAL: return "EINVAL";
    case EINTR: return "EINTR";
    case EPIPE: return "EPIPE";
    case ECHILD: return "ECHILD";
    case EAGAIN: return "EAGAIN";
    case EBADF: return "EBADF";
    case ENOMEM: return "ENOMEM";
    default: return "UNKNOWN";
    }
}

static const char *stage_name(uint32_t stage)
{
    switch (stage) {
    case EV_CHANNEL: return "channel";
    case EV_REPLY: return "reply";
    case EV_RECEIVED: return "received";
    case EV_LATE_REPLY: return "late_reply";
    case EV_PULSE: return "pulse";
    case EV_CLEANUP: return "cleanup";
    case EV_ERROR: return "error";
    default: return "unknown";
    }
}

static const char *op_name(int op)
{
    switch (op) {
    case OP_NONE: return "none";
    case OP_CHANNEL_CREATE: return "ChannelCreate(0)";
    case OP_CONNECT_ATTACH: return "ConnectAttach";
    case OP_RECEIVE: return "MsgReceive";
    case OP_REPLY: return "MsgReply";
    case OP_TIMEOUT: return "TimerTimeout";
    case OP_PIPE: return "pipe";
    case OP_CHECK: return "validation";
    default: return "unknown";
    }
}

static int64_t monotonic_ns(void)
{
    struct timespec ts;

    if (clock_gettime(CLOCK_MONOTONIC, &ts) != 0) {
        return -1;
    }
    return (int64_t)ts.tv_sec * 1000000000LL + (int64_t)ts.tv_nsec;
}

static int write_full(int fd, const void *buffer, size_t length)
{
    const char *cursor = buffer;
    size_t offset = 0;

    while (offset < length) {
        ssize_t written = write(fd, cursor + offset, length - offset);

        if (written < 0) {
            if (errno == EINTR) {
                continue;
            }
            return -1;
        }
        if (written == 0) {
            errno = EPIPE;
            return -1;
        }
        offset += (size_t)written;
    }
    return 0;
}

/*
 * Returns 1 for a complete record, 0 on timeout, -2 on EOF or a short read,
 * and -3 on a read/poll error.  errno is meaningful for -3.
 */
static int read_full_timeout(int fd, void *buffer, size_t length, int timeout_ms)
{
    char *cursor = buffer;
    size_t offset = 0;
    int64_t deadline = monotonic_ns();

    if (deadline < 0) {
        deadline = 0;
    }

    while (offset < length) {
        struct pollfd pfd;
        int wait_ms = timeout_ms;
        int poll_rc;

        if (deadline > 0) {
            int64_t remaining = deadline + (int64_t)timeout_ms * 1000000LL -
                                monotonic_ns();
            if (remaining <= 0) {
                return offset > 0 ? -2 : 0;
            }
            wait_ms = (int)((remaining + 999999LL) / 1000000LL);
        }

        pfd.fd = fd;
        pfd.events = POLLIN;
        pfd.revents = 0;
        poll_rc = poll(&pfd, 1, wait_ms);
        if (poll_rc == 0) {
            return offset > 0 ? -2 : 0;
        }
        if (poll_rc < 0) {
            if (errno == EINTR) {
                continue;
            }
            return -3;
        }
        if ((pfd.revents & (POLLIN | POLLHUP | POLLERR | POLLNVAL)) == 0) {
            continue;
        }

        {
            ssize_t got = read(fd, cursor + offset, length - offset);

            if (got < 0) {
                if (errno == EINTR) {
                    continue;
                }
                return -3;
            }
            if (got == 0) {
                return -2;
            }
            offset += (size_t)got;
        }
    }
    return 1;
}

static int read_event(int fd, struct rl_event *event)
{
    memset(event, 0, sizeof *event);
    return read_full_timeout(fd, event, sizeof *event, PIPE_TIMEOUT_MS);
}

static int send_event(int fd, const struct rl_event *event)
{
    return write_full(fd, event, sizeof *event);
}

static int wait_control(int fd)
{
    char byte;
    int rc = read_full_timeout(fd, &byte, 1, PIPE_TIMEOUT_MS);

    if (rc == 1) {
        return 1;
    }
    if (rc == 0) {
        return 0;
    }
    if (rc == -2) {
        return -2;
    }
    return -1;
}

static void event_init(struct rl_event *event, uint32_t stage)
{
    memset(event, 0, sizeof *event);
    event->stage = stage;
    event->pid = (int32_t)getpid();
}

static void event_error(struct rl_event *event, int op, int err)
{
    event_init(event, EV_ERROR);
    event->op = op;
    event->err = err;
}

static int arm_receive_timeout(void)
{
    _Uint64t timeout_ns = RECEIVE_TIMEOUT_NS;

    return TimerTimeout(CLOCK_MONOTONIC, _NTO_TIMEOUT_RECEIVE, NULL,
                        &timeout_ns, NULL);
}

static int request_valid(const struct rl_msg *msg, const struct _msg_info *info,
                         pid_t parent_pid)
{
    return msg->magic == MSG_MAGIC &&
           msg->type == RL_PING &&
           msg->request_id == REQUEST_ID &&
           msg->value == REQUEST_VALUE &&
           info->pid == parent_pid &&
           info->msglen == (int64_t)sizeof *msg;
}

static void fill_pong(struct rl_msg *pong)
{
    memset(pong, 0, sizeof *pong);
    pong->magic = MSG_MAGIC;
    pong->type = RL_PONG;
    pong->request_id = REQUEST_ID;
    pong->value = REQUEST_VALUE;
}

static int pipe_error_of(int control_rc)
{
    if (control_rc == 0) {
        return ETIMEDOUT;
    }
    if (control_rc == -2) {
        return EPIPE;
    }
    return errno;
}

static int server_roundtrip(int chid, int ctl_fd, int evt_fd, pid_t parent_pid)
{
    struct rl_msg request;
    struct rl_msg pong;
    struct _msg_info info;
    struct rl_event event;
    rcvid_t rcvid;
    int err;
    int rc;
    int control_rc;

    memset(&request, 0, sizeof request);
    memset(&info, 0, sizeof info);

    if (arm_receive_timeout() == -1) {
        event_error(&event, OP_TIMEOUT, errno);
        (void)send_event(evt_fd, &event);
        return 2;
    }

    errno = 0;
    rcvid = MsgReceive(chid, &request, sizeof request, &info);
    err = errno;
    if (rcvid == -1) {
        event_error(&event, OP_RECEIVE, err);
        (void)send_event(evt_fd, &event);
        return 2;
    }
    if (rcvid <= 0) {
        event_error(&event, OP_CHECK, EINVAL);
        (void)send_event(evt_fd, &event);
        return 2;
    }

    if (!request_valid(&request, &info, parent_pid)) {
        errno = 0;
        (void)MsgReply(rcvid, EINVAL, NULL, 0);
        event_error(&event, OP_CHECK, EINVAL);
        (void)send_event(evt_fd, &event);
        return 2;
    }

    fill_pong(&pong);
    errno = 0;
    rc = MsgReply(rcvid, 0, &pong, sizeof pong);
    err = errno;
    if (rc == -1) {
        event_error(&event, OP_REPLY, err);
        (void)send_event(evt_fd, &event);
        return 2;
    }

    event_init(&event, EV_REPLY);
    event.op = OP_REPLY;
    event.rcvid = (int64_t)rcvid;
    event.msglen = (uint32_t)info.msglen;
    event.src_pid = (int32_t)info.pid;
    if (send_event(evt_fd, &event) != 0) {
        return 2;
    }

    control_rc = wait_control(ctl_fd);
    if (control_rc != 1) {
        event_error(&event, OP_PIPE, pipe_error_of(control_rc));
        (void)send_event(evt_fd, &event);
        return 2;
    }
    return 0;
}

static int server_send_timeout(int ctl_fd, int evt_fd)
{
    struct rl_event event;
    int control_rc;

    /* The contract requires that this server never enters receive. */
    control_rc = wait_control(ctl_fd);
    if (control_rc != 1) {
        event_error(&event, OP_PIPE, pipe_error_of(control_rc));
        (void)send_event(evt_fd, &event);
        return 2;
    }
    return 0;
}

static int server_reply_timeout(int chid, int ctl_fd, int evt_fd,
                                pid_t parent_pid)
{
    struct rl_msg request;
    struct rl_msg pong;
    struct _msg_info info;
    struct rl_event event;
    rcvid_t rcvid;
    int err;
    int rc;
    int control_rc;

    memset(&request, 0, sizeof request);
    memset(&info, 0, sizeof info);

    if (arm_receive_timeout() == -1) {
        event_error(&event, OP_TIMEOUT, errno);
        (void)send_event(evt_fd, &event);
        return 2;
    }

    errno = 0;
    rcvid = MsgReceive(chid, &request, sizeof request, &info);
    err = errno;
    if (rcvid == -1) {
        event_error(&event, OP_RECEIVE, err);
        (void)send_event(evt_fd, &event);
        return 2;
    }
    if (rcvid <= 0) {
        event_error(&event, OP_CHECK, EINVAL);
        (void)send_event(evt_fd, &event);
        return 2;
    }

    if (!request_valid(&request, &info, parent_pid)) {
        errno = 0;
        (void)MsgReply(rcvid, EINVAL, NULL, 0);
        event_error(&event, OP_CHECK, EINVAL);
        (void)send_event(evt_fd, &event);
        return 2;
    }

    /* Tell the client that the PING was really received and is held. */
    event_init(&event, EV_RECEIVED);
    event.op = OP_RECEIVE;
    event.rcvid = (int64_t)rcvid;
    event.msglen = (uint32_t)info.msglen;
    event.src_pid = (int32_t)info.pid;
    if (send_event(evt_fd, &event) != 0) {
        return 2;
    }

    /*
     * Keep the rcvid until the client confirms it recorded the MsgSend
     * return.  Only then attempt the late reply.
     */
    control_rc = wait_control(ctl_fd);
    if (control_rc != 1) {
        event_error(&event, OP_PIPE, pipe_error_of(control_rc));
        (void)send_event(evt_fd, &event);
        return 2;
    }

    fill_pong(&pong);
    errno = 0;
    rc = MsgReply(rcvid, 0, &pong, sizeof pong);
    err = errno;

    event_init(&event, EV_LATE_REPLY);
    event.op = OP_REPLY;
    event.rcvid = (int64_t)rcvid;
    event.reply_rc = rc;
    event.reply_err = err;
    if (send_event(evt_fd, &event) != 0) {
        return 2;
    }

    /* Keep the channel alive until the parent has detached its coid. */
    control_rc = wait_control(ctl_fd);
    if (control_rc != 1) {
        event_error(&event, OP_PIPE, pipe_error_of(control_rc));
        (void)send_event(evt_fd, &event);
        return 2;
    }

    return (rc == -1 && err == ESRCH) ? 0 : 2;
}

static int server_pulse(int chid, int ctl_fd, int evt_fd, pid_t parent_pid)
{
    struct _pulse pulse;
    struct _msg_info info;
    struct rl_event event;
    rcvid_t rcvid;
    int err;
    int valid;
    int control_rc;

    memset(&pulse, 0, sizeof pulse);
    memset(&info, 0, sizeof info);

    if (arm_receive_timeout() == -1) {
        event_error(&event, OP_TIMEOUT, errno);
        (void)send_event(evt_fd, &event);
        return 2;
    }

    errno = 0;
    rcvid = MsgReceive(chid, &pulse, sizeof pulse, &info);
    err = errno;
    if (rcvid == -1) {
        event_error(&event, OP_RECEIVE, err);
        (void)send_event(evt_fd, &event);
        return 2;
    }
    if (rcvid != 0) {
        event_error(&event, OP_CHECK, EINVAL);
        (void)send_event(evt_fd, &event);
        return 2;
    }

    valid = pulse.type == _PULSE_TYPE &&
            pulse.subtype == _PULSE_SUBTYPE &&
            pulse.code == _PULSE_CODE_MINAVAIL &&
            pulse.value.sival_int == (int)PULSE_VALUE;

    event_init(&event, EV_PULSE);
    event.op = OP_RECEIVE;
    event.rcvid = (int64_t)rcvid;
    event.msglen = (uint32_t)info.msglen;
    event.src_pid = (int32_t)info.pid;
    event.code = (int32_t)pulse.code;
    event.sival_int = pulse.value.sival_int;
    event.err = valid ? 0 : EINVAL;
    if (send_event(evt_fd, &event) != 0) {
        return 2;
    }

    control_rc = wait_control(ctl_fd);
    if (control_rc != 1) {
        event_error(&event, OP_PIPE, pipe_error_of(control_rc));
        (void)send_event(evt_fd, &event);
        return 2;
    }

    (void)parent_pid;
    return valid ? 0 : 2;
}

static int server_main(int mode, int ctl_fd, int evt_fd, pid_t parent_pid)
{
    struct rl_event event;
    int chid;
    int result = 2;
    int err;
    int destroy_rc;

    chid = ChannelCreate(0);
    if (chid == -1) {
        err = errno;
        event_error(&event, OP_CHANNEL_CREATE, err);
        (void)send_event(evt_fd, &event);
        return err == EPERM ? 3 : 2;
    }

    event_init(&event, EV_CHANNEL);
    event.chid = chid;
    if (send_event(evt_fd, &event) != 0) {
        (void)ChannelDestroy(chid);
        return 2;
    }

    switch (mode) {
    case MODE_ROUNDTRIP:
        result = server_roundtrip(chid, ctl_fd, evt_fd, parent_pid);
        break;
    case MODE_SEND_TIMEOUT:
        result = server_send_timeout(ctl_fd, evt_fd);
        break;
    case MODE_REPLY_TIMEOUT:
        result = server_reply_timeout(chid, ctl_fd, evt_fd, parent_pid);
        break;
    case MODE_PULSE:
        result = server_pulse(chid, ctl_fd, evt_fd, parent_pid);
        break;
    default:
        result = 2;
        break;
    }

    event_init(&event, EV_CLEANUP);
    errno = 0;
    destroy_rc = ChannelDestroy(chid);
    event.err = destroy_rc == -1 ? errno : 0;
    if (send_event(evt_fd, &event) != 0) {
        result = 2;
    }
    if (event.err != 0) {
        result = 2;
    }
    return result;
}

static int harness_start(struct harness *harness, int mode, pid_t parent_pid,
                         const char *tag)
{
    int ctl[2];
    int evt[2];
    int err;
    pid_t pid;

    memset(harness, 0, sizeof *harness);
    harness->ctl_fd = -1;
    harness->evt_fd = -1;
    harness->coid = -1;
    harness->mode = mode;

    if (pipe(ctl) != 0) {
        err = errno;
        printf("%s startup=error op=pipe errno=%s errno_value=%d\n",
               tag, err_name(err), err);
        return -1;
    }
    if (pipe(evt) != 0) {
        err = errno;
        printf("%s startup=error op=pipe errno=%s errno_value=%d\n",
               tag, err_name(err), err);
        (void)close(ctl[0]);
        (void)close(ctl[1]);
        return -1;
    }

    errno = 0;
    pid = fork();
    err = errno;
    if (pid == -1) {
        printf("%s startup=error op=fork errno=%s errno_value=%d\n",
               tag, err_name(err), err);
        (void)close(ctl[0]);
        (void)close(ctl[1]);
        (void)close(evt[0]);
        (void)close(evt[1]);
        return -1;
    }

    if (pid == 0) {
        int child_rc;

        (void)close(ctl[1]);
        (void)close(evt[0]);
        (void)signal(SIGPIPE, SIG_IGN);
        (void)alarm(WATCHDOG_SECONDS);
        child_rc = server_main(mode, ctl[0], evt[1], parent_pid);
        (void)alarm(0);
        _exit(child_rc);
    }

    (void)close(ctl[0]);
    (void)close(evt[1]);
    harness->server_pid = pid;
    harness->ctl_fd = ctl[1];
    harness->evt_fd = evt[0];
    (void)signal(SIGPIPE, SIG_IGN);
    (void)alarm(WATCHDOG_SECONDS);
    return 0;
}

static int await_channel(struct harness *harness, struct rl_event *event,
                         const char *tag)
{
    int rc = read_event(harness->evt_fd, event);

    if (rc != 1) {
        printf("%s channel_event=missing pipe_result=%d\n", tag, rc);
        return 0;
    }
    if (event->stage == EV_ERROR) {
        printf("%s channel_event=error op=%s errno=%s errno_value=%d\n",
               tag, op_name(event->op), err_name(event->err), event->err);
        if (event->op == OP_CHANNEL_CREATE && event->err == EPERM) {
            return -1;
        }
        return 0;
    }
    if (event->stage != EV_CHANNEL) {
        printf("%s channel_event=unexpected stage=%s op=%s errno=%s "
               "errno_value=%d\n",
               tag, stage_name(event->stage), op_name(event->op),
               err_name(event->err), event->err);
        return 0;
    }
    if (event->pid != (int32_t)harness->server_pid) {
        printf("%s channel_event=pid_mismatch server_pid=%ld event_pid=%d\n",
               tag, (long)harness->server_pid, (int)event->pid);
        return 0;
    }
    printf("%s channel_event=ok server_pid=%ld chid=%d\n",
           tag, (long)harness->server_pid, event->chid);
    return 1;
}

static int attach_server(struct harness *harness, int chid, const char *tag)
{
    int coid;
    int err;

    errno = 0;
    coid = ConnectAttach(0, harness->server_pid, chid, _NTO_SIDE_CHANNEL, 0);
    err = errno;
    printf("%s connect_attach_rc=%d connect_attach_errno=%s "
           "connect_attach_errno_value=%d\n",
           tag, coid, err_name(coid == -1 ? err : 0),
           coid == -1 ? err : 0);
    if (coid == -1) {
        return err == EPERM ? -1 : 0;
    }
    harness->coid = coid;
    printf("%s coid=%d\n", tag, coid);
    return 1;
}

static int wait_bounded(pid_t pid, int *status)
{
    int attempt;

    for (attempt = 0; attempt < WAIT_TIMEOUT_MS / 10; attempt++) {
        pid_t rc = waitpid(pid, status, WNOHANG);

        if (rc == pid) {
            return 0;
        }
        if (rc == -1) {
            if (errno == EINTR) {
                continue;
            }
            return -1;
        }
        {
            struct timespec pause;

            pause.tv_sec = 0;
            pause.tv_nsec = 10000000L;
            (void)nanosleep(&pause, NULL);
        }
    }

    if (kill(pid, SIGKILL) != 0 && errno != ESRCH) {
        return -2;
    }
    for (;;) {
        pid_t rc = waitpid(pid, status, 0);

        if (rc == pid) {
            return 1;
        }
        if (rc == -1 && errno == EINTR) {
            continue;
        }
        return -1;
    }
}

static int child_running(struct harness *harness)
{
    int status;
    pid_t rc;

    for (;;) {
        rc = waitpid(harness->server_pid, &status, WNOHANG);
        if (rc == 0) {
            return 1;
        }
        if (rc == harness->server_pid) {
            harness->reaped = 1;
            harness->status = status;
            return 0;
        }
        if (rc == -1 && errno == EINTR) {
            continue;
        }
        return -1;
    }
}

static int harness_stop(struct harness *harness, const char *tag, char action,
                        int want_cleanup, struct rl_event *cleanup_event)
{
    int ok = 1;

    if (harness->coid >= 0) {
        int err;

        errno = 0;
        harness->detach_rc = ConnectDetach(harness->coid);
        err = errno;
        harness->detach_err = err;
        printf("%s connect_detach_rc=%d connect_detach_errno=%s "
               "connect_detach_errno_value=%d\n",
               tag, harness->detach_rc,
               err_name(harness->detach_rc == -1 ? err : 0),
               harness->detach_rc == -1 ? err : 0);
        if (harness->detach_rc != 0) {
            ok = 0;
        }
        harness->coid = -1;
    }

    if (harness->ctl_fd >= 0) {
        if (action != 0) {
            char byte = action;

            errno = 0;
            if (write_full(harness->ctl_fd, &byte, 1) != 0) {
                int err = errno;

                printf("%s control_write=error action=%c errno=%s "
                       "errno_value=%d\n",
                       tag, action, err_name(err), err);
                if (want_cleanup) {
                    ok = 0;
                }
            } else {
                printf("%s control_write=ok action=%c\n", tag, action);
            }
        }
        (void)close(harness->ctl_fd);
        harness->ctl_fd = -1;
    }

    if (want_cleanup) {
        int rc = read_event(harness->evt_fd, cleanup_event);

        if (rc == 1 && cleanup_event->stage == EV_CLEANUP) {
            printf("%s cleanup_event=ok channel_destroy_errno=%s "
                   "channel_destroy_errno_value=%d\n",
                   tag, err_name(cleanup_event->err), cleanup_event->err);
            if (cleanup_event->err != 0) {
                ok = 0;
            }
        } else {
            printf("%s cleanup_event=%s pipe_result=%d stage=%s op=%s "
                   "errno=%s errno_value=%d\n",
                   tag, rc == 1 ? "unexpected" : "missing", rc,
                   rc == 1 ? stage_name(cleanup_event->stage) : "none",
                   rc == 1 ? op_name(cleanup_event->op) : "none",
                   rc == 1 ? err_name(cleanup_event->err) : "none",
                   rc == 1 ? cleanup_event->err : 0);
            ok = 0;
        }
    }

    if (!harness->reaped) {
        harness->wait_result =
            wait_bounded(harness->server_pid, &harness->status);
        if (harness->wait_result == 0) {
            harness->reaped = 1;
        } else if (harness->wait_result == 1) {
            harness->reaped = 1;
            harness->killed = 1;
        } else {
            printf("%s wait_result=%d wait_failed=1 errno=%s errno_value=%d\n",
                   tag, harness->wait_result, err_name(errno), errno);
            ok = 0;
        }
    }

    if (harness->reaped) {
        int exited = WIFEXITED(harness->status);
        int exit_code = exited ? WEXITSTATUS(harness->status) : -1;
        int signal_no = WIFSIGNALED(harness->status)
                            ? WTERMSIG(harness->status)
                            : 0;

        printf("%s wait_reaped=1 killed=%d child_status=0x%x "
               "child_exited=%d child_exit=%d child_signal=%d\n",
               tag, harness->killed, (unsigned)harness->status,
               exited, exit_code, signal_no);
        if (!exited || exit_code != 0) {
            ok = 0;
        }
    } else {
        printf("%s wait_reaped=0\n", tag);
        ok = 0;
    }

    if (harness->evt_fd >= 0) {
        (void)close(harness->evt_fd);
        harness->evt_fd = -1;
    }
    (void)alarm(0);
    return ok;
}

static int signal_child(struct harness *harness, char action)
{
    char byte = action;
    int err;

    if (harness->ctl_fd < 0) {
        return -1;
    }
    errno = 0;
    if (write_full(harness->ctl_fd, &byte, 1) != 0) {
        err = errno;
        printf("P03 control_write=error action=%c errno=%s errno_value=%d\n",
               action, err_name(err), err);
        (void)close(harness->ctl_fd);
        harness->ctl_fd = -1;
        return -1;
    }
    printf("P03 control_write=ok action=%c\n", action);
    return 0;
}

static int finish_case(struct harness *harness, const char *tag, int ok,
                       int blocked, const char *blocked_api,
                       const char *blocked_ability, int action,
                       int want_cleanup, struct rl_event *cleanup_event)
{
    if (!harness_stop(harness, tag, (char)action, want_cleanup,
                      cleanup_event)) {
        ok = 0;
    }

    if (blocked) {
        printf("%s result=BLOCKED exit_code=3 blocked_api=%s "
               "blocked_errno=EPERM required_ability=%s\n",
               tag, blocked_api, blocked_ability);
        return 3;
    }
    if (ok) {
        printf("%s result=PASS exit_code=0\n", tag);
        return 0;
    }
    printf("%s result=FAIL exit_code=2\n", tag);
    return 2;
}

static long timed_send(int coid, const void *request, size_t request_size,
                       void *reply, size_t reply_size, int *timer_rc,
                       int *timer_err, int *send_err, int64_t *start_ns,
                       int64_t *end_ns)
{
    _Uint64t timeout_ns = SEND_TIMEOUT_NS;
    long rc;
    int tr;

    *timer_rc = -1;
    *timer_err = 0;
    *send_err = 0;
    *start_ns = monotonic_ns();
    if (*start_ns < 0) {
        *end_ns = -1;
        return -2;
    }

    errno = 0;
    tr = TimerTimeout(CLOCK_MONOTONIC,
                      _NTO_TIMEOUT_SEND | _NTO_TIMEOUT_REPLY,
                      NULL, &timeout_ns, NULL);
    *timer_rc = tr;
    *timer_err = errno;
    if (tr == -1) {
        *end_ns = monotonic_ns();
        return -3;
    }

    /* No other kernel call between TimerTimeout and MsgSend. */
    errno = 0;
    rc = MsgSend(coid, request, request_size, reply, reply_size);
    *send_err = errno;
    *end_ns = monotonic_ns();
    return rc;
}

static int case_roundtrip(void)
{
    const char *tag = "P02";
    struct harness harness;
    struct rl_event event;
    struct rl_msg request;
    struct rl_msg reply;
    int64_t start_ns = -1;
    int64_t end_ns = -1;
    int64_t elapsed_ns = -1;
    int timer_rc = -1;
    int timer_err = 0;
    long send_rc;
    int send_err;
    int ok = 1;
    int blocked = 0;
    int channel_ok = 0;
    int reply_seen = 0;
    const char *blocked_api = "none";
    const char *blocked_ability = "none";
    int rc;

    printf("%s case=roundtrip\n", tag);
    if (harness_start(&harness, MODE_ROUNDTRIP, getpid(), tag) != 0) {
        printf("%s result=FAIL exit_code=2\n", tag);
        return 2;
    }

    rc = await_channel(&harness, &event, tag);
    if (rc < 0) {
        blocked = 1;
        blocked_api = "ChannelCreate(0)";
        blocked_ability = "PROCMGR_AID_PUBLIC_CHANNEL";
        ok = 0;
        goto done;
    }
    if (rc == 0) {
        ok = 0;
        goto done;
    }
    channel_ok = 1;

    printf("%s parent_pid=%ld server_pid=%ld distinct_pids=%d\n",
           tag, (long)getpid(), (long)harness.server_pid,
           harness.server_pid != getpid());
    if (harness.server_pid == getpid()) {
        ok = 0;
    }

    rc = attach_server(&harness, event.chid, tag);
    if (rc < 0) {
        blocked = 1;
        blocked_api = "ConnectAttach";
        blocked_ability = "PROCMGR_AID_CHANNEL_CONNECT";
        ok = 0;
        goto done;
    }
    if (rc == 0) {
        ok = 0;
        goto done;
    }

    memset(&request, 0, sizeof request);
    request.magic = MSG_MAGIC;
    request.type = RL_PING;
    request.request_id = REQUEST_ID;
    request.value = REQUEST_VALUE;
    memset(&reply, 0, sizeof reply);

    send_rc = timed_send(harness.coid, &request, sizeof request,
                         &reply, sizeof reply, &timer_rc, &timer_err,
                         &send_err, &start_ns, &end_ns);
    if (start_ns >= 0 && end_ns >= start_ns) {
        elapsed_ns = end_ns - start_ns;
    }
    printf("%s send_rc=%ld send_errno=%s send_errno_value=%d "
           "send_timer_rc=%d send_timer_errno=%s "
           "send_timer_errno_value=%d send_elapsed_ns=%lld "
           "send_bytes=%lu\n",
           tag, send_rc, err_name(send_err), send_err, timer_rc,
           err_name(timer_rc == -1 ? timer_err : 0),
           timer_rc == -1 ? timer_err : 0,
           (long long)elapsed_ns, (unsigned long)sizeof request);

    printf("%s pong_magic=0x%08x pong_type=%u pong_request_id=%u "
           "pong_value=0x%08x\n",
           tag, (unsigned)reply.magic, (unsigned)reply.type,
           (unsigned)reply.request_id, (unsigned)reply.value);

    if (timer_rc != 0 || send_rc != 0 || send_err != 0 ||
        reply.magic != MSG_MAGIC || reply.type != RL_PONG ||
        reply.request_id != REQUEST_ID || reply.value != REQUEST_VALUE) {
        printf("%s pong_check=FAIL\n", tag);
        ok = 0;
    } else {
        printf("%s pong_check=ok\n", tag);
    }

    rc = read_event(harness.evt_fd, &event);
    if (rc == 1 && event.stage == EV_REPLY) {
        int recv_ok;

        reply_seen = 1;
        recv_ok = event.rcvid > 0 &&
                  event.msglen == (uint32_t)sizeof request &&
                  event.src_pid == (int32_t)getpid() &&
                  event.err == 0;
        printf("%s server_recv_rcvid=%lld server_recv_msglen=%u "
               "server_recv_src_pid=%d server_recv_ok=%d\n",
               tag, (long long)event.rcvid, (unsigned)event.msglen,
               (int)event.src_pid, recv_ok);
        if (!recv_ok) {
            ok = 0;
        }
    } else {
        printf("%s reply_event=%s pipe_result=%d stage=%s op=%s errno=%s "
               "errno_value=%d\n",
               tag, rc == 1 ? "unexpected" : "missing", rc,
               rc == 1 ? stage_name(event.stage) : "none",
               rc == 1 ? op_name(event.op) : "none",
               rc == 1 ? err_name(event.err) : "none",
               rc == 1 ? event.err : 0);
        ok = 0;
    }

done:
    return finish_case(&harness, tag, ok, blocked, blocked_api,
                       blocked_ability,
                       channel_ok ? (blocked ? 'Q' : 'D') : 0,
                       reply_seen, &event);
}

static int case_send_timeout(void)
{
    const char *tag = "P03";
    struct harness harness;
    struct rl_event event;
    struct rl_msg request;
    struct rl_msg reply;
    int64_t start_ns = -1;
    int64_t end_ns = -1;
    int64_t elapsed_ns = -1;
    int timer_rc = -1;
    int timer_err = 0;
    long send_rc = 0;
    int send_err = 0;
    int timing_ok = 0;
    int server_running = -1;
    int ok = 1;
    int blocked = 0;
    int channel_ok = 0;
    const char *blocked_api = "none";
    const char *blocked_ability = "none";
    int rc;

    printf("%s case=send-timeout\n", tag);
    if (harness_start(&harness, MODE_SEND_TIMEOUT, getpid(), tag) != 0) {
        printf("%s result=FAIL exit_code=2\n", tag);
        return 2;
    }

    rc = await_channel(&harness, &event, tag);
    if (rc < 0) {
        blocked = 1;
        blocked_api = "ChannelCreate(0)";
        blocked_ability = "PROCMGR_AID_PUBLIC_CHANNEL";
        ok = 0;
        goto done;
    }
    if (rc == 0) {
        ok = 0;
        goto done;
    }
    channel_ok = 1;

    rc = attach_server(&harness, event.chid, tag);
    if (rc < 0) {
        blocked = 1;
        blocked_api = "ConnectAttach";
        blocked_ability = "PROCMGR_AID_CHANNEL_CONNECT";
        ok = 0;
        goto done;
    }
    if (rc == 0) {
        ok = 0;
        goto done;
    }

    memset(&request, 0, sizeof request);
    request.magic = MSG_MAGIC;
    request.type = RL_PING;
    request.request_id = REQUEST_ID;
    request.value = REQUEST_VALUE;
    memset(&reply, 0, sizeof reply);

    send_rc = timed_send(harness.coid, &request, sizeof request,
                         &reply, sizeof reply, &timer_rc,
                         &timer_err, &send_err, &start_ns, &end_ns);

    if (start_ns >= 0 && end_ns >= start_ns) {
        elapsed_ns = end_ns - start_ns;
        timing_ok = elapsed_ns >= TIMEOUT_LOWER_NS &&
                    elapsed_ns <= TIMEOUT_UPPER_NS;
    }

    printf("%s timeout_ns=%llu timer_rc=%d timer_errno=%s "
           "timer_errno_value=%d send_rc=%ld send_errno=%s "
           "send_errno_value=%d elapsed_ns=%lld elapsed_ms=%lld "
           "timing_ok=%d timing_envelope_ns=%lld..%lld\n",
           tag, (unsigned long long)SEND_TIMEOUT_NS, timer_rc,
           err_name(timer_rc == -1 ? timer_err : 0),
           timer_rc == -1 ? timer_err : 0, send_rc,
           err_name(send_err), send_err,
           (long long)elapsed_ns,
           (long long)(elapsed_ns >= 0 ? elapsed_ns / 1000000 : -1),
           timing_ok, (long long)TIMEOUT_LOWER_NS,
           (long long)TIMEOUT_UPPER_NS);

    if (timer_rc != 0) {
        ok = 0;
    }
    if (send_rc != -1 || send_err != ETIMEDOUT) {
        ok = 0;
    }
    if (!timing_ok) {
        ok = 0;
    }

    server_running = child_running(&harness);
    printf("%s server_running_before_release=%d server_receive_path=disabled "
           "server_receive_calls=0\n",
           tag, server_running);
    if (server_running != 1) {
        ok = 0;
    }

done:
    return finish_case(&harness, tag, ok, blocked, blocked_api,
                       blocked_ability,
                       channel_ok ? (blocked ? 'Q' : 'D') : 0,
                       channel_ok && !harness.reaped, &event);
}

static int case_reply_timeout(void)
{
    const char *tag = "P03";
    struct harness harness;
    struct rl_event event;
    struct rl_msg request;
    struct rl_msg reply;
    int64_t start_ns = -1;
    int64_t end_ns = -1;
    int64_t elapsed_ns = -1;
    int timer_rc = -1;
    int timer_err = 0;
    long send_rc = 0;
    int send_err = 0;
    int timing_ok = 0;
    int received_seen = 0;
    int late_seen = 0;
    int64_t held_rcvid = -1;
    int ok = 1;
    int blocked = 0;
    int channel_ok = 0;
    const char *blocked_api = "none";
    const char *blocked_ability = "none";
    int rc;

    printf("%s case=reply-timeout\n", tag);
    if (harness_start(&harness, MODE_REPLY_TIMEOUT, getpid(), tag) != 0) {
        printf("%s result=FAIL exit_code=2\n", tag);
        return 2;
    }

    rc = await_channel(&harness, &event, tag);
    if (rc < 0) {
        blocked = 1;
        blocked_api = "ChannelCreate(0)";
        blocked_ability = "PROCMGR_AID_PUBLIC_CHANNEL";
        ok = 0;
        goto done;
    }
    if (rc == 0) {
        ok = 0;
        goto done;
    }
    channel_ok = 1;

    rc = attach_server(&harness, event.chid, tag);
    if (rc < 0) {
        blocked = 1;
        blocked_api = "ConnectAttach";
        blocked_ability = "PROCMGR_AID_CHANNEL_CONNECT";
        ok = 0;
        goto done;
    }
    if (rc == 0) {
        ok = 0;
        goto done;
    }

    memset(&request, 0, sizeof request);
    request.magic = MSG_MAGIC;
    request.type = RL_PING;
    request.request_id = REQUEST_ID;
    request.value = REQUEST_VALUE;
    memset(&reply, 0, sizeof reply);

    send_rc = timed_send(harness.coid, &request, sizeof request, &reply,
                         sizeof reply, &timer_rc, &timer_err, &send_err,
                         &start_ns, &end_ns);

    if (start_ns >= 0 && end_ns >= start_ns) {
        elapsed_ns = end_ns - start_ns;
        timing_ok = elapsed_ns >= TIMEOUT_LOWER_NS &&
                    elapsed_ns <= TIMEOUT_UPPER_NS;
    }

    printf("%s timeout_ns=%llu timer_rc=%d timer_errno=%s "
           "timer_errno_value=%d send_rc=%ld send_errno=%s "
           "send_errno_value=%d elapsed_ns=%lld elapsed_ms=%lld "
           "timing_ok=%d timing_envelope_ns=%lld..%lld\n",
           tag, (unsigned long long)SEND_TIMEOUT_NS, timer_rc,
           err_name(timer_rc == -1 ? timer_err : 0),
           timer_rc == -1 ? timer_err : 0, send_rc,
           err_name(send_err), send_err,
           (long long)elapsed_ns,
           (long long)(elapsed_ns >= 0 ? elapsed_ns / 1000000 : -1),
           timing_ok, (long long)TIMEOUT_LOWER_NS,
           (long long)TIMEOUT_UPPER_NS);

    if (timer_rc != 0) {
        ok = 0;
    }
    if (send_rc != -1 || send_err != ETIMEDOUT) {
        ok = 0;
    }
    if (!timing_ok) {
        ok = 0;
    }

    rc = read_event(harness.evt_fd, &event);
    if (rc == 1 && event.stage == EV_RECEIVED) {
        int recv_ok;

        received_seen = 1;
        held_rcvid = event.rcvid;
        recv_ok = event.rcvid > 0 &&
                  event.msglen == (uint32_t)sizeof request &&
                  event.src_pid == (int32_t)getpid() &&
                  event.err == 0;
        printf("%s server_received=1 server_rcvid=%lld "
               "server_recv_msglen=%u server_recv_src_pid=%d "
               "server_recv_ok=%d\n",
               tag, (long long)event.rcvid, (unsigned)event.msglen,
               (int)event.src_pid, recv_ok);
        if (!recv_ok) {
            ok = 0;
        }
    } else {
        printf("%s received_event=%s pipe_result=%d stage=%s op=%s "
               "errno=%s errno_value=%d\n",
               tag, rc == 1 ? "unexpected" : "missing", rc,
               rc == 1 ? stage_name(event.stage) : "none",
               rc == 1 ? op_name(event.op) : "none",
               rc == 1 ? err_name(event.err) : "none",
               rc == 1 ? event.err : 0);
        ok = 0;
    }

    if (received_seen) {
        if (signal_child(&harness, 'D') != 0) {
            ok = 0;
        } else {
            rc = read_event(harness.evt_fd, &event);
            if (rc == 1 && event.stage == EV_LATE_REPLY) {
                int late_ok;

                late_seen = 1;
                late_ok = event.reply_rc == -1 &&
                          event.reply_err == ESRCH &&
                          event.rcvid == held_rcvid;
                printf("%s late_reply_rc=%d late_reply_errno=%s "
                       "late_reply_errno_value=%d late_reply_rcvid=%lld "
                       "late_reply_after_client_return=1 late_reply_ok=%d\n",
                       tag, (int)event.reply_rc,
                       err_name(event.reply_err), (int)event.reply_err,
                       (long long)event.rcvid, late_ok);
                if (!late_ok) {
                    ok = 0;
                }
            } else {
                printf("%s late_reply_event=%s pipe_result=%d stage=%s "
                       "op=%s errno=%s errno_value=%d\n",
                       tag, rc == 1 ? "unexpected" : "missing", rc,
                       rc == 1 ? stage_name(event.stage) : "none",
                       rc == 1 ? op_name(event.op) : "none",
                       rc == 1 ? err_name(event.err) : "none",
                       rc == 1 ? event.err : 0);
                ok = 0;
            }
        }
    }

done:
    return finish_case(&harness, tag, ok, blocked, blocked_api,
                       blocked_ability,
                       channel_ok ? (blocked ? 'Q' : 'D') : 0,
                       late_seen, &event);
}

static int case_pulse(void)
{
    const char *tag = "P04";
    struct harness harness;
    struct rl_event event;
    struct sched_param scheduling;
    int sched_rc = -1;
    int sched_err = 0;
    int pulse_rc = -1;
    int pulse_err = 0;
    int pulse_seen = 0;
    int ok = 1;
    int blocked = 0;
    int channel_ok = 0;
    const char *blocked_api = "none";
    const char *blocked_ability = "none";
    int rc;

    printf("%s case=pulse\n", tag);
    if (harness_start(&harness, MODE_PULSE, getpid(), tag) != 0) {
        printf("%s result=FAIL exit_code=2\n", tag);
        return 2;
    }

    rc = await_channel(&harness, &event, tag);
    if (rc < 0) {
        blocked = 1;
        blocked_api = "ChannelCreate(0)";
        blocked_ability = "PROCMGR_AID_PUBLIC_CHANNEL";
        ok = 0;
        goto done;
    }
    if (rc == 0) {
        ok = 0;
        goto done;
    }
    channel_ok = 1;

    rc = attach_server(&harness, event.chid, tag);
    if (rc < 0) {
        blocked = 1;
        blocked_api = "ConnectAttach";
        blocked_ability = "PROCMGR_AID_CHANNEL_CONNECT";
        ok = 0;
        goto done;
    }
    if (rc == 0) {
        ok = 0;
        goto done;
    }

    memset(&scheduling, 0, sizeof scheduling);
    errno = 0;
    sched_rc = SchedGet(0, 0, &scheduling);
    sched_err = errno;
    printf("%s sched_get_rc=%d sched_get_errno=%s sched_get_errno_value=%d "
           "send_priority=%d\n",
           tag, sched_rc, err_name(sched_rc == -1 ? sched_err : 0),
           sched_rc == -1 ? sched_err : 0, scheduling.sched_priority);
    if (sched_rc == -1) {
        ok = 0;
    } else {
        errno = 0;
        pulse_rc = MsgSendPulse(harness.coid, scheduling.sched_priority,
                                _PULSE_CODE_MINAVAIL, PULSE_VALUE);
        pulse_err = errno;
        printf("%s pulse_send_rc=%d pulse_send_errno=%s "
               "pulse_send_errno_value=%d pulse_code=%d pulse_value=%ld\n",
               tag, pulse_rc, err_name(pulse_err), pulse_err,
               (int)_PULSE_CODE_MINAVAIL, (long)PULSE_VALUE);
        if (pulse_rc != 0 || pulse_err != 0) {
            ok = 0;
        }
    }

    rc = read_event(harness.evt_fd, &event);
    if (rc == 1 && event.stage == EV_PULSE) {
        int pulse_ok;

        pulse_seen = 1;
        pulse_ok = event.rcvid == 0 &&
                   event.code == (int32_t)_PULSE_CODE_MINAVAIL &&
                   event.sival_int == (int32_t)PULSE_VALUE &&
                   event.err == 0;
        printf("%s server_recv_rcvid=%lld server_pulse_code=%d "
               "server_pulse_value=%d server_recv_msglen=%u "
               "server_src_pid=%d pulse_ok=%d\n",
               tag, (long long)event.rcvid, (int)event.code,
               (int)event.sival_int, (unsigned)event.msglen,
               (int)event.src_pid, pulse_ok);
        if (!pulse_ok) {
            ok = 0;
        }
    } else {
        printf("%s pulse_event=%s pipe_result=%d stage=%s op=%s errno=%s "
               "errno_value=%d\n",
               tag, rc == 1 ? "unexpected" : "missing", rc,
               rc == 1 ? stage_name(event.stage) : "none",
               rc == 1 ? op_name(event.op) : "none",
               rc == 1 ? err_name(event.err) : "none",
               rc == 1 ? event.err : 0);
        ok = 0;
    }

done:
    return finish_case(&harness, tag, ok, blocked, blocked_api,
                       blocked_ability,
                       channel_ok ? (blocked || !pulse_seen ? 'Q' : 'D') : 0,
                       channel_ok && pulse_seen, &event);
}

static int usage(void)
{
    fprintf(stderr,
            "usage: ipc_probe {roundtrip|send-timeout|reply-timeout|pulse}\n");
    return 64;
}

int main(int argc, char **argv)
{
    setvbuf(stdout, NULL, _IONBF, 0);
    if (argc != 2) {
        return usage();
    }
    if (strcmp(argv[1], "roundtrip") == 0) {
        return case_roundtrip();
    }
    if (strcmp(argv[1], "send-timeout") == 0) {
        return case_send_timeout();
    }
    if (strcmp(argv[1], "reply-timeout") == 0) {
        return case_reply_timeout();
    }
    if (strcmp(argv[1], "pulse") == 0) {
        return case_pulse();
    }
    return usage();
}
