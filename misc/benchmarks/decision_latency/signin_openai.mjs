import { chatgpt } from "./devkit.mjs";

let session = await chatgpt.getSession();
console.log("before", JSON.stringify({ status: session.status, sharing: session.sharing }));
if (session.status !== "connected" || !session.sharing) {
  session = await chatgpt.signIn();
  console.log("after", JSON.stringify({ status: session.status, sharing: session.sharing }));
}
try {
  const models = await chatgpt.listModels();
  console.log("models", JSON.stringify(models.map((m) => m.slug)));
} catch (error) {
  console.log("listModels error", error?.code, error?.message);
}
process.exit(0);
