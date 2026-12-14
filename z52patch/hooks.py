"""Build-time shared BL call-site hook bus for Z5 II C1.20.

Multiple features can subscribe to the same stock BL call site via HookSpec.
At build time, hooks targeting the same VA are grouped and compiled into a
single AArch64 trampoline that:
  1. Saves x29, x30 and argument registers x0..x7 into a 64-byte regs[] frame.
  2. Runs all `stage="before"` subscribers in ascending (priority, order) order,
     passing `uint64_t regs[8]` so subscribers can inspect or modify arguments.
  3. Reloads x0..x7 and calls the original stock callee via linker-resolved BL.
  4. Stores return registers x0..x1 back into regs[0..1] and runs all
     `stage="after"` subscribers in ascending (priority, order) order.
  5. Reloads x0..x1, restores x29, x30, and returns to the original caller.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .image import require

VALID_STAGES = ("before", "after")


@dataclass(frozen=True)
class HookSpec:
    """Declarative subscription to a stock BL call site."""

    target_va: int
    orig_callee: int
    fn: str
    stage: str = "before"
    priority: int = 50
    purpose: str = ""

    def __post_init__(self) -> None:
        require(self.stage in VALID_STAGES, f"Invalid HookSpec stage '{self.stage}' (expected {VALID_STAGES})")
        require(bool(self.fn) and self.fn.isidentifier(), f"Invalid HookSpec C symbol name: {self.fn!r}")
        require((self.target_va & 3) == 0, f"HookSpec target_va must be 4-byte aligned: {self.target_va:#x}")
        require((self.orig_callee & 3) == 0, f"HookSpec orig_callee must be 4-byte aligned: {self.orig_callee:#x}")


def _emit_trampoline_c(
    tramp_sym: str,
    orig_sym: str,
    before_fns: list[str],
    after_fns: list[str],
) -> list[str]:
    """Emit a self-contained AArch64 naked trampoline for one shared BL call site."""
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
        for _, spec in entries[1:]:
            require(
                spec.orig_callee == orig_callee,
                f"HookSpec orig_callee mismatch at {target_va:#x}: "
                f"{spec.orig_callee:#x} != {orig_callee:#x}",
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

        tramp_blocks.append(_emit_trampoline_c(tramp_sym, orig_sym, before_fns, after_fns))
        records.append(
            {
                "target_va": target_va,
                "target_va_hex": hex(target_va),
                "orig_callee": orig_callee,
                "orig_callee_hex": hex(orig_callee),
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
        "/* Auto-generated shared BL call-site hook chains. Do not edit. */",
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
