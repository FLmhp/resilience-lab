/*
 * P00: prove this binary runs on the expected QNX 8.0 x86_64 guest.
 *
 * uname().machine is SI_MACHINE (the platform name, "x86pc" on this QNX
 * x86_64 image), while uname -p / confstr(_CS_ARCHITECTURE) reports the
 * instruction-set architecture ("x86_64").  Both values are logged as
 * observed; only the architecture is required to be x86_64.
 *
 * Exit 0 only when sysname, release, architecture and machine all match.
 */
#include <stdio.h>
#include <string.h>
#include <unistd.h>
#include <sys/utsname.h>

static int has_prefix(const char *value, const char *prefix)
{
    return strncmp(value, prefix, strlen(prefix)) == 0;
}

int main(void)
{
    struct utsname uts;
    char arch[64];
    size_t arch_len;
    int sysname_ok;
    int release_ok;
    int arch_ok;
    int machine_ok;
    int ok;

    alarm(8);

    if (uname(&uts) != 0) {
        perror("P00 uname");
        fprintf(stderr, "P00 result=FAIL\n");
        return 2;
    }

    arch[0] = '\0';
    arch_len = confstr(_CS_ARCHITECTURE, arch, sizeof arch);
    arch[sizeof arch - 1] = '\0';
    if (arch_len == 0 || arch_len > sizeof arch) {
        fprintf(stderr,
                "P00 confstr(_CS_ARCHITECTURE) failed: returned=%zu\n",
                arch_len);
        arch[0] = '\0';
    }

    printf("P00 sysname=%s\n", uts.sysname);
    printf("P00 release=%s\n", uts.release);
    printf("P00 machine=%s\n", uts.machine);
    printf("P00 architecture=%s\n", arch);
    printf("P00 pid=%ld\n", (long)getpid());

    sysname_ok = strcmp(uts.sysname, "QNX") == 0;
    release_ok = has_prefix(uts.release, "8.0.");
    arch_ok = strcmp(arch, "x86_64") == 0;
    machine_ok = strcmp(uts.machine, "x86pc") == 0 ||
                 strcmp(uts.machine, "x86_64") == 0;
    ok = sysname_ok && release_ok && arch_ok && machine_ok;

    printf("P00 check sysname=%s release=%s architecture=%s machine=%s\n",
           sysname_ok ? "ok" : "mismatch",
           release_ok ? "ok" : "mismatch",
           arch_ok ? "ok" : "mismatch",
           machine_ok ? "ok" : "mismatch");
    printf("P00 result=%s\n", ok ? "PASS" : "FAIL");
    return ok ? 0 : 2;
}
