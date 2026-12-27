"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import * as React from "react";
import { toast } from "sonner";

import {
  Badge,
  Button,
  Card,
  CardContent,
  CardHeader,
  CardTitle,
  EmptyState,
  ErrorState,
  Select,
  Textarea,
} from "@/components/ui";
import { api, request } from "@/lib/api";
import { readTutor } from "@/lib/tutor";
import type { AssistantReply, Me, Page } from "@/lib/types";

const TOOL_LABELS: Record<string, string> = {
  search_knowledge_base: "Looked it up in your course material",
  get_learner_progress: "Checked your progress",
  get_course_info: "Checked your course structure",
  create_support_ticket: "Raised a support ticket for you",
  recommend_content: "Found what to study next",
};

const SUGGESTIONS = [
  "How am I doing so far?",
  "What should I study next?",
  "Explain this topic in simpler terms",
];

type Message = Pick<AssistantReply, "citations" | "tool_calls"> & {
  role: "user" | "assistant";
  content: string;
};

export default function LearnerAskPage() {
  const me = useQuery({ queryKey: ["me"], queryFn: () => api.get<Me>("/api/v1/auth/me") });
  if (me.error) return <ErrorState error={me.error} retry={() => me.refetch()} />;
  if (!me.data?.learner_id) return null;
  return <Tutor key={me.data.learner_id} learner={me.data.learner_id} />;
}

function Tutor({ learner }: { learner: string }) {
  const client = useQueryClient();
  const [question, setQuestion] = React.useState("");
  const [conversationId, setConversationId] = React.useState<string | null>(null);
  const [draft, setDraft] = React.useState("");
  const controller = React.useRef<AbortController | null>(null);
  React.useEffect(() => () => controller.current?.abort(), []);
  const recent = useQuery({
    queryKey: ["tutor", learner, "recent"],
    queryFn: () => api.get<Page<{ id: string; title: string }>>("/api/v1/conversations", {
      kind: "learner_assistant", limit: 30,
    }),
  });
  const history = useQuery({
    queryKey: ["tutor", learner, conversationId],
    queryFn: () => api.get<Message[]>(`/api/v1/assistant/messages/${conversationId}`),
    enabled: Boolean(conversationId),
  });
  const messages = history.data ?? [];
  const turns = messages.flatMap((message, index) => {
    const reply = messages[index + 1];
    return message.role === "user" && reply?.role === "assistant"
      ? [{ question: message.content, reply }] : [];
  });

  const ask = useMutation({
    mutationFn: async (text: string) => {
      const abort = new AbortController();
      controller.current = abort;
      setDraft("");
      const response = await request<Response>("/api/v1/assistant/ask/stream", {
        method: "POST", stream: true, signal: abort.signal,
        body: { question: text, conversation_id: conversationId },
      });
      return readTutor(response, chunk => setDraft(previous => previous + chunk));
    },
    onSuccess: (reply, text) => {
      client.setQueryData<Message[]>(["tutor", learner, reply.conversation_id], [
        ...messages,
        { role: "user", content: text, citations: [], tool_calls: [] },
        { role: "assistant", content: reply.answer, citations: reply.citations, tool_calls: reply.tool_calls },
      ]);
      setConversationId(reply.conversation_id);
      void recent.refetch();
      setQuestion("");
      if (reply.tool_calls.some((call) => call.name === "create_support_ticket")) {
        toast.info("That has been passed to a person on the support team");
      }
    },
    onSettled: () => { controller.current = null; },
  });

  const send = (text: string) => {
    if (!ask.isPending && !history.isLoading && !history.error && text.trim().length > 2) {
      setQuestion(text.trim());
      ask.mutate(text.trim());
    }
  };

  return (
    <>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h1 className="text-xl font-semibold tracking-tight">Ask a question</h1>
        <Select aria-label="Recent conversations" className="w-full sm:w-72" disabled={ask.isPending}
          value={conversationId ?? ""} onChange={event => {
            setConversationId(event.target.value || null);
            setQuestion("");
            ask.reset();
          }}>
          <option value="">New conversation</option>
          {recent.data?.items.map(chat => <option key={chat.id} value={chat.id}>{chat.title}</option>)}
        </Select>
      </div>
      <p className="mt-1 text-xs text-muted-foreground">
        Answers come from your organization&apos;s own course material, with the sources shown.
        If the material does not cover it, you will be told rather than guessed at.
      </p>

      <div className="mt-4 space-y-4">
        {recent.error && <ErrorState error={recent.error} retry={() => recent.refetch()} />}
        {history.error && <ErrorState error={history.error} retry={() => history.refetch()} />}
        {history.isLoading && <p role="status">Loading conversation…</p>}
        {!conversationId && !ask.isPending && (
          <EmptyState
            title="What would you like to know?"
            action={
              <div className="mt-3 flex flex-wrap justify-center gap-2">
                {SUGGESTIONS.map((s) => (
                  <Button key={s} variant="secondary" size="sm" onClick={() => send(s)}>
                    {s}
                  </Button>
                ))}
              </div>
            }
          />
        )}

        {turns.map((turn, index) => (
          <Card key={index}>
            <CardHeader className="break-words">
              <CardTitle>{turn.question}</CardTitle>
            </CardHeader>
            <CardContent className="space-y-3">
              <p className="whitespace-pre-wrap break-words text-sm leading-relaxed">{turn.reply.content}</p>

              {turn.reply.tool_calls.length > 0 && (
                <ul className="flex flex-wrap gap-1.5">
                  {turn.reply.tool_calls.map((call, i) => (
                    <li key={i}>
                      <Badge>{TOOL_LABELS[call.name] ?? call.name}</Badge>
                    </li>
                  ))}
                </ul>
              )}

              {turn.reply.citations.length > 0 && (
                <div>
                  <p className="text-2xs font-semibold uppercase tracking-wide text-muted-foreground">
                    Where this came from
                  </p>
                  <ol className="mt-1.5 space-y-1.5">
                    {turn.reply.citations.map((citation, i) => (
                      <li
                        key={`${citation.chunk_id}-${i}`}
                        className="rounded-md border border-border bg-muted/40 p-2 text-2xs"
                      >
                        <span className="font-medium">{citation.document_name}</span>
                        {citation.page && (
                          <span className="text-muted-foreground"> · page {citation.page}</span>
                        )}
                        <p className="mt-1 leading-relaxed text-muted-foreground">
                          {citation.snippet.slice(0, 220)}
                          {citation.snippet.length > 220 && "…"}
                        </p>
                      </li>
                    ))}
                  </ol>
                </div>
              )}
            </CardContent>
          </Card>
        ))}
      </div>

      {ask.isPending && (
        <Card className="mt-4 break-words p-4">
          <CardTitle>{ask.variables}</CardTitle>
          <p role="status" className="mt-3 whitespace-pre-wrap text-sm leading-relaxed">
            {draft || "Checking your course material…"}
          </p>
        </Card>
      )}
      {ask.error && ask.error.name !== "AbortError" && (
        <p role="alert" className="mt-3 text-sm">{ask.error.message}</p>
      )}
      <form
        className="sticky bottom-0 mt-4 flex gap-2 border-t border-border bg-background pt-4"
        onSubmit={(event) => {
          event.preventDefault();
          send(question);
        }}
      >
        <Textarea
          value={question}
          maxLength={4000}
          disabled={ask.isPending}
          onChange={(event) => { setQuestion(event.target.value); ask.reset(); }}
          onKeyDown={(event) => {
            if (event.key === "Enter" && (event.metaKey || event.ctrlKey)) {
              event.currentTarget.form?.requestSubmit();
            }
          }}
          placeholder="Ask about your course…"
          className="min-h-[56px]"
          aria-label="Question"
        />
        {ask.isPending ? (
          <Button type="button" variant="secondary" onClick={() => controller.current?.abort()}>Stop</Button>
        ) : <Button type="submit" disabled={question.trim().length < 3 || history.isLoading || !!history.error}>
          Ask
        </Button>}
      </form>
    </>
  );
}
