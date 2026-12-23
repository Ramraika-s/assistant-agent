import * as fs from "node:fs";
import * as os from "node:os";
import * as path from "node:path";
import { describe, expect, it, vi } from "vitest";

vi.mock("vscode", () => ({
  extensions: {
    getExtension: () => undefined,
  },
  workspace: {
    isTrusted: true,
    onDidGrantWorkspaceTrust: undefined,
    workspaceFolders: [],
  },
  EventEmitter: class EventEmitter {
    event = () => ({ dispose: () => {} });
    fire() {}
    dispose() {}
  },
}));

import { checkDirectoryExists, validateRecreateFolderPath } from "../src/workspaceTrust";

describe("Task 19C — validateRecreateFolderPath & checkDirectoryExists", () => {
  it("rejects paths outside homeDir, homeDir itself, and protected directories", () => {
    const tmpHome = fs.mkdtempSync(path.join(os.tmpdir(), "ide-19c-home-"));
    try {
      expect(validateRecreateFolderPath("/tmp/outside-home-dir", { homeDir: tmpHome }).ok).toBe(
        false,
      );
      expect(validateRecreateFolderPath(tmpHome, { homeDir: tmpHome }).ok).toBe(false);
      expect(
        validateRecreateFolderPath(path.join(tmpHome, ".ssh", "sub"), { homeDir: tmpHome }).ok,
      ).toBe(false);
      expect(
        validateRecreateFolderPath(path.join(tmpHome, ".config", "foo"), { homeDir: tmpHome }).ok,
      ).toBe(false);
      expect(
        validateRecreateFolderPath(
          path.join(tmpHome, "assistant-agent", "runtime", "credentials", "x"),
          { homeDir: tmpHome },
        ).ok,
      ).toBe(false);

      const valid = validateRecreateFolderPath(path.join(tmpHome, "Desktop", "calculator"), {
        homeDir: tmpHome,
      });
      expect(valid.ok).toBe(true);
    } finally {
      fs.rmSync(tmpHome, { recursive: true, force: true });
    }
  });

  it("checks real directory existence accurately", async () => {
    const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "ide-19c-dir-"));
    try {
      const filePath = path.join(tmpDir, "file.txt");
      fs.writeFileSync(filePath, "hello", "utf8");
      expect(await checkDirectoryExists(tmpDir)).toBe(true);
      expect(await checkDirectoryExists(filePath)).toBe(false);
      expect(await checkDirectoryExists(path.join(tmpDir, "missing"))).toBe(false);
      expect(await checkDirectoryExists(null)).toBe(false);
    } finally {
      fs.rmSync(tmpDir, { recursive: true, force: true });
    }
  });
});
