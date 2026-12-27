import type { AssistantReply } from "./types";

export async function readTutor(response: Response, onText: (text: string) => void): Promise<AssistantReply> {
  const reader = response.body?.getReader();
  if (!reader) throw new Error("The tutor did not send an answer.");
  const decoder = new TextDecoder();
  let buffer = "";
  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) throw new Error("The connection closed before the answer was saved.");
      buffer += decoder.decode(value, { stream: true });
      let end;
      while ((end = buffer.indexOf("\n")) !== -1) {
        const event = JSON.parse(buffer.slice(0, end));
        buffer = buffer.slice(end + 1);
        if (event.type === "error") throw new Error(event.message);
        if (event.type === "delta") onText(event.text);
        if (event.type === "done") return event.reply;
      }
    }
  } finally {
    reader.releaseLock();
  }
}
