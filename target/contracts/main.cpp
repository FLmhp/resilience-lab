/*
 * rl-contract-check: fixed T03 fixture verifier.
 *
 * Runs only from the verified release directory with no arguments and reads
 * exactly ./contract-v1.ndjson.  It never accepts paths, flags, or remote input.
 */

#include "../common/contracts.hpp"

#include <cstdio>
#include <iostream>
#include <string>

int main(int argc, char** argv) {
    (void)argv;
    if (argc != 1) {
        std::fputs("usage: rl-contract-check (no arguments)\n", stderr);
        return 2;
    }

    std::string fixture_text;
    std::string error;
    if (!rl::contract::load_fixture_file(rl::contract::kFixtureFileName, fixture_text, error)) {
        std::fprintf(stderr, "rl-contract-check: %s\n", error.c_str());
        return 2;
    }
    std::string p1_fixture_text;
    if (!rl::contract::load_fixture_file(rl::contract::kFixtureFileNameP1, p1_fixture_text, error)) {
        std::fprintf(stderr, "rl-contract-check: %s\n", error.c_str());
        return 2;
    }

    std::size_t cases = 0;
    std::size_t p1_cases = 0;
    bool passed = false;
    bool p1_passed = false;
    if (!rl::contract::verify_fixture_text(fixture_text, std::cout, cases, passed, error)) {
        std::fprintf(stderr, "rl-contract-check: %s\n", error.c_str());
        return 2;
    }
    if (!rl::contract::verify_fixture_text(p1_fixture_text, std::cout, p1_cases, p1_passed, error)) {
        std::fprintf(stderr, "rl-contract-check: %s\n", error.c_str());
        return 2;
    }
    cases += p1_cases;

    if (!passed || !p1_passed) {
        std::cout << "T03 contract result=FAIL cases=" << cases << "\n";
        return 1;
    }
    std::cout << "T03 contract result=PASS cases=" << cases << "\n";
    return 0;
}
