import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, within } from "@testing-library/react";
import { expect, it, vi } from "vitest";

import MyLearningPage from "@/app/learn/page";
import LessonReaderPage from "@/app/learn/courses/[id]/page";

vi.mock("next/navigation", () => ({
  useParams: () => ({ id: "safety" }),
  useSearchParams: () => new URLSearchParams("lesson=second"),
}));

const courses = [
  { course_id: "it", course_title: "IT basics", progress: 0 },
  { course_id: "safety", course_title: "Workplace safety", progress: 0.5 },
  { course_id: "sales", course_title: "Sales skills", progress: 1 },
];

function portal(page: React.ReactNode, entries = courses) {
  const client = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity } } });
  client.setQueryData(["me"], { learner_id: "ana" });
  client.setQueryData(["learner", "ana"], {
    full_name: "Ana Silva",
    enrollments: entries.map((e) => ({
      ...e, id: e.course_id,
      completed_lesson_ids: e.progress ? ["first"] : [],
      status: e.progress === 1 ? "completed" : "active",
    })),
  });
  client.setQueryData(["assessments", "mine"], { items: [] });
  client.setQueryData(["course", "safety"], {
    title: "Workplace safety",
    modules: [{ id: "a", title: "Getting ready", position: 0, lessons: [
      { id: "first", title: "Introduction" },
      { id: "second", title: "Fire exits", estimated_minutes: 8, content: "Look for the green signs." },
    ] }],
  });
  render(<QueryClientProvider client={client}>{page}</QueryClientProvider>);
}

it("resumes the first unfinished lesson in an active course ahead of new courses", () => {
  portal(<MyLearningPage />);
  expect(screen.getByRole("link", { name: "Resume lesson" })).toHaveAttribute(
    "href", "/learn/courses/safety?lesson=second",
  );
  expect(screen.getByText("Fire exits")).toBeVisible();
});

it("combines progress filters and title search with an empty-state reset", () => {
  portal(<MyLearningPage />);
  const list = within(screen.getByRole("region", { name: "My courses" }));
  fireEvent.click(list.getByRole("button", { name: "Completed" }));
  expect(list.getByText("Sales skills")).toBeVisible();
  expect(list.queryByText("IT basics")).toBeNull();
  fireEvent.change(list.getByRole("searchbox"), { target: { value: "  SAFETY " } });
  fireEvent.click(list.getByRole("button", { name: "Reset filters" }));
  expect(list.getAllByRole("listitem")).toHaveLength(3);
});

it("offers review instead of resuming completed courses", () => {
  portal(<MyLearningPage />, [courses[2]]);
  expect(screen.getByText("All courses complete")).toBeVisible();
  expect(screen.queryByRole("link", { name: "Resume lesson" })).toBeNull();
  expect(screen.getByRole("link", { name: /Sales skills/ })).toHaveAttribute("href", "/learn/courses/sales");
});

it("opens a linked lesson and permits collapsing it", () => {
  portal(<LessonReaderPage />);
  expect(screen.getByText("Look for the green signs.")).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "Fire exits" }));
  expect(screen.queryByText("Look for the green signs.")).toBeNull();
});
