"""Build-time shared BL / B-tail call-site hook bus for Z5 II C1.20.

Multiple features can subscribe to the same stock branch site via HookSpec.
At build time, hooks targeting the same VA are grouped and compiled into a
single AArch64 trampoline supporting three generic branch kinds:

  1. kind="bl" (default, link=True):
     Replaces stock `BL orig_callee` with `BL tramp`. Saves x29/x30 and x0..x7
     into regs[0..7], runs `before` subscribers, calls `BL orig_callee`, saves
     x0..x1, runs `after` subscribers, reloads x0..x1, and returns.

  2. kind="b_call" (link=False):
     Replaces stock tail-call `B orig_callee` with `B tramp`. Uses the exact
     same call-and-return trampoline body (caller's x30 is preserved and used
     by `ret` to return to the caller's caller).

  3. kind="b_tail_regs" (link=False):
     Replaces stock intra-function block-tail `B orig_target` with `B tramp`.
     Saves x29/x30, all GPRs x0..x28 into regs[0..28], and FP/SIMD q0..q8,
     runs `before` subscribers (which may inspect/modify any regs[0..28]),
     reloads q0..q8 and x0..x28, restores x29/x30, and jumps via `B orig_target`.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .image import require

VALID_STAGES = ("before", "after")
VALID_KINDS = ("bl", "b_call", "b_tail_regs")


@dataclass(frozen=True)
class HookSpec:
    """Declarative subscription to a stock BL or B branch site."""

    target_va: int
    orig_callee: int
    fn: str
    stage: str = "before"
    priority: int = 50
    purpose: str = ""
    kind: str = "bl"

    def __post_init__(self) -> None:
        require(self.stage in VALID_STAGES, f"Invalid HookSpec stage '{self.stage}' (expected {VALID_STAGES})")
        require(self.kind in VALID_KINDS, f"Invalid HookSpec kind '{self.kind}' (expected {VALID_KINDS})")
        if self.kind == "b_tail_regs":
            require(
                self.stage == "before",
                f"HookSpec kind='b_tail_regs' at {self.target_va:#x} only supports stage='before'",
            )
        require(bool(self.fn) and self.fn.isidentifier(), f"Invalid HookSpec C symbol name: {self.fn!r}")
        require((self.target_va & 3) == 0, f"HookSpec target_va must be 4-byte aligned: {self.target_va:#x}")
        require((self.orig_callee & 3) == 0, f"HookSpec orig_callee must be 4-byte aligned: {self.orig_callee:#x}")

    @property
    def link(self) -> bool:
        return self.kind == "bl"


def _emit_call_trampoline_c(
    tramp_sym: str,
    orig_sym: str,
    before_fns: list[str],
    after_fns: list[str],
) -> list[str]:
    """Emit a self-contained AArch64 naked trampoline for a BL or tail-call B site."""
    asm_lines = [
        '        "sub sp, sp, #80\\n"',
        '        "stp x29, x30, [sp, #0]\\n"',
        '        "mov x29, sp\\n"',
        '        "stp x0, x1, [sp, #16]\\n"',
        '        "stp x2, x3, [sp, #32]\\n"',
        '        "stp x4, x5, [sp, #48]\\n"',
        '        "stp x6, x7, [sp, #64]\\n"',
    ]
    for fn in before_fns:
        asm_lines.append('        "add x0, sp, #16\\n"')
        asm_lines.append(f'        "bl {fn}\\n"')

    asm_lines.extend([
        '        "ldp x0, x1, [sp, #16]\\n"',
        '        "ldp x2, x3, [sp, #32]\\n"',
        '        "ldp x4, x5, [sp, #48]\\n"',
        '        "ldp x6, x7, [sp, #64]\\n"',
        f'        "bl {orig_sym}\\n"',
        '        "stp x0, x1, [sp, #16]\\n"',
    ])

    for fn in after_fns:
        asm_lines.append('        "add x0, sp, #16\\n"')
        asm_lines.append(f'        "bl {fn}\\n"')

    asm_lines.extend([
        '        "ldp x0, x1, [sp, #16]\\n"',
        '        "ldp x29, x30, [sp, #0]\\n"',
        '        "add sp, sp, #80\\n"',
        '        "ret\\n"',
    ])

    return [
        f"__attribute__((naked)) void {tramp_sym}(void) {{",
        "    __asm__ volatile(",
        *asm_lines,
        "    );",
        "}",
    ]


def _emit_tail_regs_trampoline_c(
    tramp_sym: str,
    orig_sym: str,
    before_fns: list[str],
) -> list[str]:
    """Emit a register-preserving AArch64 naked trampoline for an intra-function tail B."""
    asm_lines = [
        '        "sub sp, sp, #400\\n"',
        '        "stp x29, x30, [sp, #0]\\n"',
        '        "mov x29, sp\\n"',
        '        "stp x0, x1, [sp, #16]\\n"',
        '        "stp x2, x3, [sp, #32]\\n"',
        '        "stp x4, x5, [sp, #48]\\n"',
        '        "stp x6, x7, [sp, #64]\\n"',
        '        "stp x8, x9, [sp, #80]\\n"',
        '        "stp x10, x11, [sp, #96]\\n"',
        '        "stp x12, x13, [sp, #112]\\n"',
        '        "stp x14, x15, [sp, #128]\\n"',
        '        "stp x16, x17, [sp, #144]\\n"',
        '        "stp x18, x19, [sp, #160]\\n"',
        '        "stp x20, x21, [sp, #176]\\n"',
        '        "stp x22, x23, [sp, #192]\\n"',
        '        "stp x24, x25, [sp, #208]\\n"',
        '        "stp x26, x27, [sp, #224]\\n"',
        '        "str x28, [sp, #240]\\n"',
        '        "stp q0, q1, [sp, #256]\\n"',
        '        "stp q2, q3, [sp, #288]\\n"',
        '        "stp q4, q5, [sp, #320]\\n"',
        '        "stp q6, q7, [sp, #352]\\n"',
        '        "str q8, [sp, #384]\\n"',
    ]
    for fn in before_fns:
        asm_lines.append('        "add x0, sp, #16\\n"')
        asm_lines.append(f'        "bl {fn}\\n"')

    asm_lines.extend([
        '        "ldr q8, [sp, #384]\\n"',
        '        "ldp q6, q7, [sp, #352]\\n"',
        '        "ldp q4, q5, [sp, #320]\\n"',
        '        "ldp q2, q3, [sp, #288]\\n"',
        '        "ldp q0, q1, [sp, #256]\\n"',
        '        "ldr x28, [sp, #240]\\n"',
        '        "ldp x26, x27, [sp, #224]\\n"',
        '        "ldp x24, x25, [sp, #208]\\n"',
        '        "ldp x22, x23, [sp, #192]\\n"',
        '        "ldp x20, x21, [sp, #176]\\n"',
        '        "ldp x18, x19, [sp, #160]\\n"',
        '        "ldp x16, x17, [sp, #144]\\n"',
        '        "ldp x14, x15, [sp, #128]\\n"',
        '        "ldp x12, x13, [sp, #112]\\n"',
        '        "ldp x10, x11, [sp, #96]\\n"',
        '        "ldp x8, x9, [sp, #80]\\n"',
        '        "ldp x6, x7, [sp, #64]\\n"',
        '        "ldp x4, x5, [sp, #48]\\n"',
        '        "ldp x2, x3, [sp, #32]\\n"',
        '        "ldp x0, x1, [sp, #16]\\n"',
        '        "ldp x29, x30, [sp, #0]\\n"',
        '        "add sp, sp, #400\\n"',
        f'        "b {orig_sym}\\n"',
    ])

    return [
        f"__attribute__((naked)) void {tramp_sym}(void) {{",
        "    __asm__ volatile(",
        *asm_lines,
        "    );",
        "}",
    ]


def generate_hooks_source(hooks: list[HookSpec], out_c: Path) -> list[dict]:
    """Group HookSpecs by target_va, emit gen/z52_hooks.c, and return patch metadata."""
    require(len(hooks) > 0, "generate_hooks_source called with no hooks")

    grouped: dict[int, list[tuple[int, HookSpec]]] = {}
    for order_idx, spec in enumerate(hooks):
        grouped.setdefault(spec.target_va, []).append((order_idx, spec))

    all_extern_fns: list[str] = []
    seen_fns: set[str] = set()
    records: list[dict] = []
    tramp_blocks: list[list[str]] = []

    for target_va in sorted(grouped):
        entries = grouped[target_va]
        orig_callee = entries[0][1].orig_callee
        kind = entries[0][1].kind
        for _, spec in entries[1:]:
            require(
                spec.orig_callee == orig_callee,
                f"HookSpec orig_callee mismatch at {target_va:#x}: "
                f"{spec.orig_callee:#x} != {orig_callee:#x}",
            )
            require(
                spec.kind == kind,
                f"HookSpec kind mismatch at {target_va:#x}: "
                f"{spec.kind!r} != {kind!r}",
            )

        before = sorted(
            ((spec.priority, order_idx, spec) for order_idx, spec in entries if spec.stage == "before"),
            key=lambda t: (t[0], t[1]),
        )
        after = sorted(
            ((spec.priority, order_idx, spec) for order_idx, spec in entries if spec.stage == "after"),
            key=lambda t: (t[0], t[1]),
        )

        before_fns = [t[2].fn for t in before]
        after_fns = [t[2].fn for t in after]
        for fn in before_fns + after_fns:
            if fn not in seen_fns:
                seen_fns.add(fn)
                all_extern_fns.append(fn)

        va_tag = f"{target_va:08x}"
        tramp_sym = f"z52_hook_chain_{va_tag}"
        orig_sym = f"z52_hook_orig_{va_tag}"

        if kind == "b_tail_regs":
            tramp_blocks.append(_emit_tail_regs_trampoline_c(tramp_sym, orig_sym, before_fns))
        else:
            tramp_blocks.append(_emit_call_trampoline_c(tramp_sym, orig_sym, before_fns, after_fns))

        records.append(
            {
                "target_va": target_va,
                "target_va_hex": hex(target_va),
                "orig_callee": orig_callee,
                "orig_callee_hex": hex(orig_callee),
                "kind": kind,
                "link": (kind == "bl"),
                "trampoline_sym": tramp_sym,
                "orig_sym": orig_sym,
                "before": [
                    {"fn": t[2].fn, "priority": t[2].priority, "purpose": t[2].purpose}
                    for t in before
                ],
                "after": [
                    {"fn": t[2].fn, "priority": t[2].priority, "purpose": t[2].purpose}
                    for t in after
                ],
            }
        )

    lines: list[str] = [
        "/* Auto-generated shared BL/B-tail call-site hook chains. Do not edit. */",
        "#include <stdint.h>",
        "",
    ]
    for fn in all_extern_fns:
        lines.append(f"extern void {fn}(uint64_t *regs);")
    lines.append("")
    for rec in records:
        lines.append(f"extern void {rec['orig_sym']}(void);")
    lines.append("")
    for block in tramp_blocks:
        lines.extend(block)
        lines.append("")

    out_c.parent.mkdir(parents=True, exist_ok=True)
    out_c.write_text("\n".join(lines), encoding="utf-8")
    return records
