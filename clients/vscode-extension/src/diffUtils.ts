/**
 * Pure reverse-application of a standard unified diff onto the current (post-edit) file text.
 * Returns null if hunks cannot be matched cleanly against the current text.
 */
export function reverseApplyUnifiedDiff(currentText: string, unifiedDiff: string): string | null {
  if (!unifiedDiff.trim()) {
    return null;
  }
  const hasTrailingNewline = currentText.endsWith("\n");
  const lines = currentText.length === 0 ? [] : currentText.split("\n");
  if (hasTrailingNewline) {
    lines.pop();
  }

  const diffLines = unifiedDiff.replace(/\r\n/g, "\n").split("\n");
  const hunks: Array<{
    oldStart: number;
    oldCount: number;
    newStart: number;
    newCount: number;
    ops: Array<{ kind: " " | "+" | "-"; text: string }>;
  }> = [];

  let i = 0;
  const hunkRe = /^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@/;
  while (i < diffLines.length) {
    const match = hunkRe.exec(diffLines[i]);
    if (!match) {
      i += 1;
      continue;
    }
    const hunk = {
      oldStart: Number(match[1]),
      oldCount: match[2] === undefined ? 1 : Number(match[2]),
      newStart: Number(match[3]),
      newCount: match[4] === undefined ? 1 : Number(match[4]),
      ops: [] as Array<{ kind: " " | "+" | "-"; text: string }>,
    };
    i += 1;
    while (i < diffLines.length) {
      const line = diffLines[i];
      if (line.startsWith("@@ ") || line.startsWith("diff --git ")) {
        break;
      }
      if (line.startsWith("\\ No newline at end of file")) {
        i += 1;
        continue;
      }
      const prefix = line[0];
      if (prefix === " " || prefix === "+" || prefix === "-") {
        hunk.ops.push({ kind: prefix, text: line.slice(1) });
      } else {
        break;
      }
      i += 1;
    }
    hunks.push(hunk);
  }

  if (hunks.length === 0) {
    return null;
  }

  const result = [...lines];
  // Apply hunks in reverse order so earlier line indices remain valid.
  for (let h = hunks.length - 1; h >= 0; h -= 1) {
    const hunk = hunks[h];
    const startIdx = Math.max(0, hunk.newStart - 1);
    const expectedAfter: string[] = [];
    const restoredBefore: string[] = [];
    for (const op of hunk.ops) {
      if (op.kind === " ") {
        expectedAfter.push(op.text);
        restoredBefore.push(op.text);
      } else if (op.kind === "+") {
        expectedAfter.push(op.text);
      } else {
        restoredBefore.push(op.text);
      }
    }

    const slice = result.slice(startIdx, startIdx + expectedAfter.length);
    if (
      slice.length !== expectedAfter.length ||
      slice.some((line, idx) => line !== expectedAfter[idx])
    ) {
      return null;
    }
    result.splice(startIdx, expectedAfter.length, ...restoredBefore);
  }

  if (result.length === 0) {
    return "";
  }
  return hasTrailingNewline ? `${result.join("\n")}\n` : result.join("\n");
}
