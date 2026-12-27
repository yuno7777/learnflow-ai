import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";

import CertificatePage from "@/app/learn/courses/[id]/certificate/page";
import { api } from "@/lib/api";

vi.mock("next/navigation", () => ({ useParams: () => ({ id: "safety" }) }));

function showCertificate() {
  const client = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity } } });
  client.setQueryData(["me"], { learner_id: "ana" });
  render(<QueryClientProvider client={client}><CertificatePage /></QueryClientProvider>);
}

it("prints the verified record for the current learner", async () => {
  const get = vi.spyOn(api, "get").mockResolvedValue({
    learner_name: "Ana Silva", course_title: "Safety", organization_name: "Acme",
    lesson_count: 3, completed_at: "2026-01-13T00:00:00Z", certificate_id: "record-id",
  });
  const print = vi.spyOn(window, "print").mockImplementation(() => {});
  showCertificate();
  expect(await screen.findByText("Ana Silva")).toBeVisible();
  expect(get).toHaveBeenCalledWith("/api/v1/learners/ana/certificates/safety");
  expect(screen.getByText("record-id")).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: /Print or save PDF/ }));
  expect(print).toHaveBeenCalledOnce();
  vi.restoreAllMocks();
});

it("withholds print controls when verification fails", async () => {
  vi.spyOn(api, "get").mockRejectedValue(new Error("Verification failed"));
  showCertificate();
  expect(await screen.findByRole("alert")).toHaveTextContent("Verification failed");
  expect(screen.queryByRole("button", { name: /Print or save PDF/ })).toBeNull();
  vi.restoreAllMocks();
});
