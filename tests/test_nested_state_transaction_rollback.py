"""Execute the exact emitted canonical-state transaction fragment with a JDK.

This is a state-runtime regression, not a live Minecraft GameTest.
"""
import shutil
import subprocess

import pytest

from minecraft_mod_ai.structured_state_runtime import _COMMON


def test_nested_caught_failure_rolls_back_all_host_owned_state(tmp_path):
    if not shutil.which("javac") or not shutil.which("java"):
        pytest.skip("JDK not installed")
    begin = _COMMON.index("private static final ThreadLocal<Boolean> $mmmInsideTransaction")
    end = _COMMON.index("private static java.util.List<String> $mmmChangedInvariantFailures", begin)
    fields = _COMMON[begin:end]
    begin = _COMMON.index("private static void $mmmAtomicStateAction(")
    end = _COMMON.index("/**", begin)
    transaction = _COMMON[begin:end]
    source = """
public class TransactionProbe {
    static final java.util.Map<String,Object> $mmmState = new java.util.HashMap<>();
    static final java.util.Map<String,java.util.Map<String,Object>> $mmmScopedState = new java.util.HashMap<>();
    static java.util.List<String> $mmmChangedInvariantFailures(java.util.Set<String> t, java.util.Map<String,Object> c) { return java.util.List.of(); }
""" + fields + transaction + """
    public static void main(String[] args) {
        var context = new java.util.HashMap<String,Object>();
        context.put("value", 1);
        $mmmState.put("balance", 10);
        $mmmScopedState.put("inventory", new java.util.HashMap<>(java.util.Map.of("actor", 3)));
        try {
            $mmmAtomicStateAction("outer", context, () -> {
                $mmmState.put("balance", 5);
                try {
                    $mmmAtomicStateAction("inner", context, () -> {
                        $mmmScopedState.get("inventory").put("actor", 0);
                        context.put("value", 2);
                        throw new IllegalArgumentException("nested failure");
                    });
                } catch (IllegalArgumentException deliberatelyCaught) {}
                $mmmState.put("reward", 1);
            });
            throw new AssertionError("outer transaction committed");
        } catch (IllegalStateException expected) {
            if (!expected.getMessage().contains("ROLLBACK_ONLY")) throw expected;
        }
        if (!$mmmState.equals(java.util.Map.of("balance", 10))) throw new AssertionError($mmmState);
        if (!$mmmScopedState.get("inventory").equals(java.util.Map.of("actor", 3))) throw new AssertionError($mmmScopedState);
        if (!context.equals(java.util.Map.of("value", 1))) throw new AssertionError(context);
        $mmmAtomicStateAction("next", context, () -> {
            $mmmAtomicStateAction("success", context, () -> $mmmState.put("balance", 20));
        });
        if (!$mmmState.equals(java.util.Map.of("balance", 20))) throw new AssertionError($mmmState);
    }
}
"""
    path = tmp_path / "TransactionProbe.java"
    path.write_text(source, encoding="utf-8")
    subprocess.run(["javac", str(path)], check=True, capture_output=True, text=True)
    subprocess.run(["java", "-cp", str(tmp_path), "TransactionProbe"], check=True, capture_output=True, text=True)
