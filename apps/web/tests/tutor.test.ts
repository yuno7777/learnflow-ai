import { expect, it } from "vitest";
import { readTutor } from "@/lib/tutor";

function response(input: string) {
  const bytes = new TextEncoder().encode(input);
  return new Response(new ReadableStream({
    start(controller) {
      for (const byte of bytes) controller.enqueue(Uint8Array.of(byte));
      controller.close();
    },
  }));
}

it("decodes split UTF-8 tokens and treats the committed reply as authoritative", async () => {
  const chunks: string[] = [];
  const answer = await readTutor(response(
    '{"type":"delta","text":"caf\u00e9"}\n{"type":"done","reply":{"answer":"Final"}}\n'
  ), chunk => chunks.push(chunk));
  expect(chunks).toEqual(["caf\u00e9"]);
  expect(answer.answer).toBe("Final");
});

it("never accepts truncated or failed streams as an answer", async () => {
  await expect(readTutor(response('{"type":"delta","text":"x"}\n'), () => {})).rejects.toThrow();
  await expect(readTutor(response('{"type":"error","message":"Retry"}\n'), () => {})).rejects.toThrow("Retry");
});
