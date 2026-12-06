/*
 * rl-hamprobe: fixed, bounded supervised child for the optional HAM backend.
 *
 * The HAM starts it from an absolute path, waits for its natural exit after
 * 1.5 s, then runs the attached CONDDEATH restart action.  It accepts no
 * arguments and touches nothing; its only purpose is to make a real HAM
 * death/restart cycle observable without involving any project workload or
 * the Supervisor.
 */

#include <cstdio>
#include <unistd.h>

int main() {
    std::printf("RL_HAM_PROBE pid=%ld phase=start\n", static_cast<long>(getpid()));
    std::fflush(stdout);
    usleep(1500000);
    return 0;
}
