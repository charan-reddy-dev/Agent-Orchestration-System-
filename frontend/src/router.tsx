import { createBrowserRouter, type RouteObject } from "react-router";

import { HomeRedirect, RequireAuth } from "./components/AppShell";
import { RouteError } from "./components/Resilience";
import { NotFoundPage } from "./pages/NotFoundPage";
import { RunPage } from "./pages/RunPage";
import { RunsPage } from "./pages/RunsPage";
import { SignInPage } from "./pages/SignInPage";

export const routes: RouteObject[] = [
  { path: "/signin", element: <SignInPage />, errorElement: <RouteError /> },
  {
    element: <RequireAuth />,
    errorElement: <RouteError />,
    children: [
      { index: true, element: <HomeRedirect /> },
      { path: "w/:workspaceId/runs", element: <RunsPage /> },
      { path: "w/:workspaceId/new", lazy: () => import("./pages/NewRunPage").then((m) => ({ Component: m.NewRunPage })) },
      { path: "w/:workspaceId/documents", lazy: () => import("./pages/UploadsPage").then((m) => ({ Component: m.UploadsPage })) },
      { path: "w/:workspaceId/agents", lazy: () => import("./pages/AgentsPage").then((m) => ({ Component: m.AgentsPage })) },
      { path: "w/:workspaceId/style", lazy: () => import("./pages/StylePage").then((m) => ({ Component: m.StylePage })) },
      { path: "w/:workspaceId/usage", lazy: () => import("./pages/UsagePage").then((m) => ({ Component: m.UsagePage })) },
      { path: "w/:workspaceId/activity", lazy: () => import("./pages/ActivityPage").then((m) => ({ Component: m.ActivityPage })) },
      { path: "w/:workspaceId/settings", lazy: () => import("./pages/WorkspaceSettingsPage").then((m) => ({ Component: m.WorkspaceSettingsPage })) },
      { path: "runs/:runId", element: <RunPage /> },
      // Rarely visited pages load on first use, keeping the main bundle lean.
      { path: "admin", lazy: () => import("./pages/AdminConsolePage").then((m) => ({ Component: m.AdminConsolePage })) },
      { path: "admin/access", lazy: () => import("./pages/AdminAccessPage").then((m) => ({ Component: m.AdminAccessPage })) },
    ],
  },
  {
    path: "*",
    element: (
      <main className="content" id="main">
        <NotFoundPage />
      </main>
    ),
  },
];

export const router = createBrowserRouter(routes);
