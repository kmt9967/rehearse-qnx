# Security

Rehearse executes the machine code you give it inside an emulated CPU. The program has no direct
access to your files, network or operating system: every library call goes to a Python handler.
With `--root DIR` it can read files below `DIR`.

This is a testing tool, not a sandbox for hostile code. The emulator (Unicorn) is a large C
program that has had memory-safety bugs. Do not use Rehearse to open malware.

Please report a vulnerability through
[GitHub's private reporting](https://github.com/kmt9967/rehearse-qnx/security/advisories/new),
not in a public issue.
