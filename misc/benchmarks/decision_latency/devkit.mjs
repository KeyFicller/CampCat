// Shared Sign in with ChatGPT DevKit client for the OpenAI latency benchmarks.
// Requires the @siwc/local build from KeyFicller/sign-in-with-chatgpt-devkit.
import { createCipheriv, createDecipheriv, randomBytes } from "node:crypto";
import { execFile } from "node:child_process";
import { homedir } from "node:os";
import { dirname, join } from "node:path";
import { pathToFileURL } from "node:url";
import { promisify } from "node:util";

const execFileAsync = promisify(execFile);
const siwc = process.env.SIWC_LOCAL || "/tmp/siwc-devkit/packages/local/dist/index.js";
const dist = dirname(siwc);
const { createChatGPT } = await import(pathToFileURL(siwc).href);
const { ConnectionStore } = await import(pathToFileURL(join(dist, "storage.js")).href);
const { refreshConnection } = await import(pathToFileURL(join(dist, "oauth.js")).href);

const APP_ID = process.env.SIWC_APP_ID || "learnopengl.shader-editor";
const KEYCHAIN_ACCOUNT = process.env.SIWC_KEYCHAIN_ACCOUNT || "chatgpt-aes";

async function keychainKey() {
  const { stdout } = await execFileAsync("security", [
    "find-generic-password", "-s", APP_ID, "-a", KEYCHAIN_ACCOUNT, "-w",
  ]);
  return Buffer.from(stdout.trim(), "base64");
}

const encryption = {
  id: "macos-keychain-aes-gcm-v1",
  isAvailable() { return process.platform === "darwin"; },
  async encrypt(plaintext) {
    const iv = randomBytes(12);
    const cipher = createCipheriv("aes-256-gcm", await keychainKey(), iv);
    const body = Buffer.concat([cipher.update(plaintext, "utf8"), cipher.final()]);
    return Buffer.concat([iv, cipher.getAuthTag(), body]);
  },
  async decrypt(ciphertext) {
    const buf = Buffer.from(ciphertext);
    const decipher = createDecipheriv("aes-256-gcm", await keychainKey(), buf.subarray(0, 12));
    decipher.setAuthTag(buf.subarray(12, 28));
    return Buffer.concat([decipher.update(buf.subarray(28)), decipher.final()]).toString("utf8");
  },
};

export const chatgpt = createChatGPT({
  appName: "LearnOpenGL Shader Editor",
  appId: APP_ID,
  redirectPort: 0,
  credentialEncryption: encryption,
});

export async function listModelSlugs() {
  const models = await chatgpt.listModels();
  return models.map((model) => model.slug);
}

// Mirrors the DevKit's credential refresh, without its per-request keychain
// unlock, so repeated measurements do not include local keychain I/O.
export async function loadAccessToken() {
  const store = new ConnectionStore(join(homedir(), ".config", APP_ID), encryption);
  return store.withLock(async () => {
    const saved = await store.read();
    if (!saved) throw new Error("Sign in with ChatGPT first.");
    let profile = saved.profiles.find((entry) => entry.id === saved.activeProfileId);
    if (!profile || profile.status !== "connected" || !profile.credentials) {
      throw new Error("Sign in with ChatGPT first.");
    }
    if (profile.pendingRefresh || profile.credentials.expiresAt <= Date.now() + 60_000) {
      const refreshed = await refreshConnection(profile, AbortSignal.timeout(60_000), async (rotation) => {
        profile = { ...profile, pendingRefresh: rotation, savedAt: new Date().toISOString() };
        saved.profiles = saved.profiles.map((entry) => entry.id === profile.id ? profile : entry);
        await store.write(saved);
      });
      profile = { ...refreshed, id: profile.id, label: profile.label };
      saved.profiles = saved.profiles.map((entry) => entry.id === profile.id ? profile : entry);
      await store.write(saved);
    }
    return profile.credentials.accessToken;
  });
}
