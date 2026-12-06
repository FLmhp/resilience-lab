/*
 * P01: prove C++17 compilation, the C++ runtime, and execution of a
 * dynamically linked target binary.  The program derives its own basename
 * from argv[0] with std::optional<std::string> and requires it to be
 * "cpp17_probe".
 */

/* -std=c++17 defines __STRICT_ANSI__, which hides the QNX/POSIX
 * declarations (including alarm) in the SDK headers. */
#ifndef _QNX_SOURCE
#define _QNX_SOURCE 1
#endif

#include <unistd.h>

#include <iostream>
#include <optional>
#include <string>

static_assert(__cplusplus >= 201703L,
              "cpp17_probe requires C++17 or newer");

namespace {

std::optional<std::string> basename_of(const std::string &path)
{
    if (path.empty()) {
        return std::nullopt;
    }
    const std::string::size_type slash = path.find_last_of('/');
    if (slash == std::string::npos) {
        return path;
    }
    if (slash + 1 >= path.size()) {
        return std::nullopt;
    }
    return path.substr(slash + 1);
}

}  // namespace

int main(int argc, char **argv)
{
    alarm(8);

    if (argc < 1 || argv[0] == nullptr) {
        std::cout << "P01 argv0=<missing>\n";
        std::cout << "P01 result=FAIL\n";
        return 2;
    }

    const std::string argv0{argv[0]};
    const std::optional<std::string> base = basename_of(argv0);

#ifdef __cpp_lib_optional
    std::cout << "P01 __cpp_lib_optional=" << __cpp_lib_optional << "\n";
#endif
    std::cout << "P01 __cplusplus=" << __cplusplus << "\n";
    std::cout << "P01 argv0=" << argv0 << "\n";

    if (!base) {
        std::cout << "P01 basename=<missing>\n";
        std::cout << "P01 result=FAIL\n";
        return 2;
    }

    const bool ok = (*base == "cpp17_probe");
    std::cout << "P01 basename=" << *base << "\n";
    std::cout << "P01 expected_basename=cpp17_probe match="
              << (ok ? "yes" : "no") << "\n";
    std::cout << "P01 result=" << (ok ? "PASS" : "FAIL") << "\n";
    return ok ? 0 : 2;
}
