"use client";

import { useQuery } from "@tanstack/react-query";
import { Award, Printer } from "lucide-react";
import Link from "next/link";
import { useParams } from "next/navigation";

import { Button, EmptyState, ErrorState, Skeleton } from "@/components/ui";
import { api, ApiError } from "@/lib/api";
import type { Me } from "@/lib/types";

import styles from "./certificate.module.css";

interface Certificate {
  certificate_id: string;
  learner_name: string;
  course_title: string;
  organization_name: string;
  lesson_count: number;
  completed_at: string;
}

export default function CertificatePage() {
  const { id } = useParams<{ id: string }>();
  const me = useQuery({ queryKey: ["me"], queryFn: () => api.get<Me>("/api/v1/auth/me") });
  const learner = me.data?.learner_id;
  const record = useQuery({
    queryKey: ["certificate", learner, id],
    queryFn: () => api.get<Certificate>(`/api/v1/learners/${learner}/certificates/${id}`),
    enabled: Boolean(learner),
    retry: false,
    refetchOnMount: "always",
    gcTime: 0,
  });
  const data = record.data;
  const error = me.error ?? record.error;
  const unavailable = (error instanceof ApiError && error.status === 404) || (me.data && !learner);
  const verified = !error && !record.isFetching && learner && data;

  return (
    <div className={styles.sheet}>
      <div className="mb-5 flex flex-wrap items-center justify-between gap-3 print:hidden">
        <Link className="text-sm text-primary hover:underline" href={`/learn/courses/${id}`}>
          ← Back to course
        </Link>
        {verified && (
          <Button onClick={() => window.print()}>
            <Printer size={16} aria-hidden /> Print or save PDF
          </Button>
        )}
      </div>
      {unavailable ? (
        <EmptyState
          title="Certificate unavailable"
          description="Complete every lesson in the published course to unlock your certificate."
        />
      ) : error ? (
        <ErrorState error={error} retry={() => me.error ? me.refetch() : record.refetch()} />
      ) : !verified ? (
        <Skeleton className="h-64" />
      ) : (
        <article className="break-words rounded-xl border border-primary/30 bg-card p-2 text-center sm:p-4 print:bg-white print:text-black">
          <div className="border border-primary/20 px-4 py-8 sm:px-12 sm:py-10">
            <Award className="mx-auto text-primary" size={44} aria-hidden />
            <p className="mt-3 font-medium">{data.organization_name}</p>
            <h1 className="mt-5 text-xs font-semibold uppercase tracking-widest text-primary">
              Certificate of completion
            </h1>
            <p className="mt-6 font-serif text-3xl sm:text-5xl">{data.learner_name}</p>
            <p className="mt-4 text-sm text-muted-foreground print:text-black">
              completed {data.lesson_count === 1 ? "one lesson" : `all ${data.lesson_count} lessons`} in
            </p>
            <p className="mt-2 text-xl font-semibold sm:text-2xl">{data.course_title}</p>
            <dl className="mt-8 grid gap-4 border-t pt-5 text-sm sm:grid-cols-2 print:grid-cols-2">
              <div>
                <dt className="text-xs text-muted-foreground print:text-black">Completed</dt>
                <dd className="mt-1">
                  <time dateTime={data.completed_at}>
                    {new Date(data.completed_at).toLocaleDateString("en", { dateStyle: "long", timeZone: "UTC" })}
                  </time>
                </dd>
              </div>
              <div>
                <dt className="text-xs text-muted-foreground print:text-black">Enrollment reference</dt>
                <dd className="mt-1 break-all font-mono text-xs">{data.certificate_id}</dd>
              </div>
            </dl>
          </div>
        </article>
      )}
    </div>
  );
}
