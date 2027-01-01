import { createBrowserRouter, type RouteObject } from "react-router";

import { HomeRedirect, RequireAuth } from "./components/AppShell";
import { RouteError } from "./components/Resilience";
import { ActivityPage } from "./pages/ActivityPage";
import { AgentsPage } from "./pages/AgentsPage";
import { NewRunPage } from "./pages/NewRunPage";
import { NotFoundPage } from "./pages/NotFoundPage";
import { RunPage } from "./pages/RunPage";
import { RunsPage } from "./pages/RunsPage";
import { SignInPage } from "./pages/SignInPage";
import { UploadsPage } from "./pages/UploadsPage";
import { UsagePage } from "./pages/UsagePage";
import { WorkspaceSettingsPage } from "./pages/WorkspaceSettingsPage";

export const routes: RouteObject[] = [
  { path: "/signin", element: <SignInPage />, errorElement: <RouteError /> },
  {
    element: <RequireAuth />,
    errorElement: <RouteError />,
    children: [
      { index: true, element: <HomeRedirect /> },
      { path: "w/:workspaceId/runs", element: <RunsPage /> },
      { path: "w/:workspaceId/new", element: <NewRunPage /> },
      { path: "w/:workspaceId/documents", element: <UploadsPage /> },
      { path: "w/:workspaceId/agents", element: <AgentsPage /> },
      { path: "w/:workspaceId/style", lazy: () => import("./pages/StylePage").then((m) => ({ Component: m.StylePage })) },
      { path: "w/:workspaceId/usage", element: <UsagePage /> },
      { path: "w/:workspaceId/activity", element: <ActivityPage /> },
      { path: "w/:workspaceId/settings", element: <WorkspaceSettingsPage /> },
      { path: "runs/:runId", element: <RunPage /> },
      // Rarely visited pages load on first use, keeping the main bundle under 500 kB.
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
