// Shared Sign in with ChatGPT DevKit client for the OpenAI latency benchmarks.
// Requires the @siwc/local build from KeyFicller/sign-in-with-chatgpt-devkit.
import { createCipheriv, createDecipheriv, randomBytes } from "node:crypto";
import { execFile } from "node:child_process";
import { promisify } from "node:util";
import { pathToFileURL } from "node:url";

const execFileAsync = promisify(execFile);
const siwc = process.env.SIWC_LOCAL || "/tmp/siwc-devkit/packages/local/dist/index.js";
const { createChatGPT } = await import(pathToFileURL(siwc).href);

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
