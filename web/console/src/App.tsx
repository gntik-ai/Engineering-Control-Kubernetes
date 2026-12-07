import { Alert, Button, Link, Logo, NavList, SidebarLayout, ThemeCycleButton, ThemeSwitcher, type NavGroup } from '@gntik-ai/ui';
import {
  FolderKanban,
  LayoutDashboard,
  ListOrdered,
  ListTodo,
  LogOut,
  PhoneCall,
  Sparkles,
} from '@gntik-ai/icons';
import { useEffect, useState, type ComponentType, type ReactNode } from 'react';
import { signOut } from './api';
import { DashboardPage } from './pages/Dashboard';
import { NotFoundPage } from './pages/NotFound';
import { BacklogPage } from './pages/Backlog';
import { ProjectsPage } from './pages/Projects';
import { CallsPage } from './pages/Calls';
import { BudgetsPage, LegacyQueue } from './pages/Queues';
import { SupervisorPage } from './pages/Supervisor';
import { ProjectWorkspace } from './pages/Workspace';
import { usePageTitle } from './parts';
import { ACCOUNTS, ADMIN, BASE, INBOX, PROJECT_NAME, RUN, RUNS, WORKSPACE, lastProject, projectSettingsUrl, isAutomation, isFormerReview, isReviewView, navigate, placeUrl, useLocation } from './router';
import { SupervisorPanel } from './supervisor';

/** The navigation. The inbox and the runs are in the project workspace, under its global group. */
const navigation: NavGroup[] = [
  {
    id: 'administration',
    label: 'Administration',
    items: [
      { label: 'Dashboard', href: ADMIN, icon: LayoutDashboard },
      { label: 'Projects', href: `${BASE}/projects`, icon: FolderKanban },
      { label: 'Backlog', href: `${BASE}/backlog`, icon: ListTodo },
      { label: 'Budgets', href: `${BASE}/budgets`, icon: ListOrdered },
      { label: 'Calls', href: `${BASE}/calls`, icon: PhoneCall },
      { label: 'Supervisor', href: `${BASE}/supervisor`, icon: Sparkles },
    ],
  },
];

const ADMIN_VIEWS: Record<string, { title: string; Page: ComponentType }> = {
  [ADMIN]: { title: 'Administrator Console', Page: DashboardPage },
  [`${BASE}/projects`]: { title: 'Projects', Page: ProjectsPage },
  [`${BASE}/backlog`]: { title: 'Backlog', Page: BacklogPage },
  [`${BASE}/budgets`]: { title: 'Budgets', Page: BudgetsPage },
  [`${BASE}/calls`]: { title: 'Calls', Page: CallsPage },
  [`${BASE}/supervisor`]: { title: 'Supervisor', Page: SupervisorPage },
};

/** An address that moved: the browser is taken to where it is now. */
function Moved({ to }: { to: string }) {
  useEffect(() => navigate(to, { replace: true }), [to]);
  return null;
}

function SignOut({ onError }: { onError: (message: string) => void }) {
  const [pending, setPending] = useState(false);
  const run = () => {
    setPending(true);
    signOut().catch((error: unknown) => {
      if (error instanceof DOMException && error.name === 'AbortError') return;
      setPending(false);
      onError(error instanceof Error ? error.message : 'Sign-out failed; the session is still active.');
    });
  };
  return (
    <Button
      variant="ghost"
      size="sm"
      icon={LogOut}
      aria-label="Sign out"
      className="max-sm:w-8 max-sm:px-0"
      loading={pending}
      onClick={run}
    >
      <span className="hidden sm:inline">Sign out</span>
    </Button>
  );
}

function AdministratorConsole({
  current, title, actions, children,
}: {
  current: string;
  title: string;
  actions: ReactNode;
  children: ReactNode;
}) {
  usePageTitle(title);
  return (
    <SidebarLayout
      fullScreen
      mainId="console-main"
      storageKey="engineering-console-sidebar"
      sidebarLabel="Administrator Console"
      sidebarHeader={({ collapsed }) => <Logo size={26} wordmark={!collapsed} />}
      sidebar={({ collapsed, closeDrawer }) => (
        <NavList
          groups={navigation}
          currentHref={current}
          collapsed={collapsed}
          label="Administrator Console"
          onNavigate={closeDrawer}
        />
      )}
      topbar={
        <div className="flex min-w-0 flex-1 items-center gap-2">
          <span className="hidden text-sm font-semibold text-foreground md:inline">Administrator Console</span>
          <div className="ms-auto flex items-center gap-2">
            <Link href={BASE} className="text-center text-xs leading-tight sm:text-sm">Project workspace</Link>
            <SupervisorPanel />
            {actions}
          </div>
        </div>
      }
    >
      {children}
    </SidebarLayout>
  );
}

export default function App() {
  const [problem, setProblem] = useState<string | null>(null);
  const { path, query } = useLocation();
  const current = path.replace(/\/$/, '');
  const actions = (
    <>
      <ThemeCycleButton size="sm" variant="ghost" className="sm:hidden" />
      <ThemeSwitcher size="sm" showLabels={false} className="hidden sm:inline-flex" />
      <SignOut onError={setProblem} />
    </>
  );
  const notice = problem ? (
    <Alert tone="destructive" title="Could not sign out" description={problem} onDismiss={() => setProblem(null)} />
  ) : null;

  const settings = current.startsWith(BASE + '/settings/') ? current.slice((BASE + '/settings/').length) : '';
  // A page for all projects is shown beside one project's navigation: the one the address
  // names, else the one last worked in, else the default.
  const beside = query.get('project') ?? lastProject();
  if (isAutomation(settings) && settings !== 'assignments') {
    return <ProjectWorkspace name={beside} view={settings} global actions={actions} notice={notice} />;
  }
  if (settings === 'supervisor') return <ProjectWorkspace name={beside} view="supervisor-settings" global actions={actions} notice={notice} />;
  if (settings === 'stats') {
    return <ProjectWorkspace name={beside} view="stats" global actions={actions} notice={notice} />;
  }
  if (current === ACCOUNTS) {
    return <ProjectWorkspace name={beside} view="accounts" global actions={actions} notice={notice} />;
  }
  if (current === INBOX || current === RUNS || current === RUN) {
    const view = current === INBOX ? 'inbox' : current === RUNS ? 'runs' : 'run';
    return <ProjectWorkspace name={beside} view={view} global actions={actions} notice={notice} />;
  }
  if (current === WORKSPACE || current.startsWith(`${WORKSPACE}/`)) {
    const [name = '', ...rest] = current.slice(WORKSPACE.length + 1).split('/');
    const subpath = rest.join('/');
    const [group, page = ''] = rest;
    if (group === 'reviews' && rest.length === 2 && isReviewView(page)) {
      return <ProjectWorkspace name={name} view={page} actions={actions} notice={notice} />;
    }
    // An address of a view Reviews had before leads to where its panel is now.
    if (group === 'reviews' && rest.length === 2 && isFormerReview(page)) {
      return <Moved to={placeUrl(name, page, window.location.hash.slice(1), query)} />;
    }
    if (rest[0] === 'automation' && rest.length === 2 && isAutomation(rest[1] ?? '')) {
      return <ProjectWorkspace name={name} view={rest[1] as import('./router').AutomationView} actions={actions} notice={notice} />;
    }
    if (subpath !== '' && subpath !== 'queue' && subpath !== 'bugs' && subpath !== 'supervisor' && subpath !== 'settings/connections' && subpath !== 'settings/project') return <NotFoundPage />;
    const view = subpath === 'settings/connections' ? 'connections' : subpath === 'settings/project' ? 'general' : subpath || 'dashboard';
    return <ProjectWorkspace name={name} view={view} actions={actions} notice={notice} />;
  }
  // The page of one project was in the Administrator Console: it is under the project's settings.
  if (current === `${BASE}/project`) {
    const named = query.get('name') ?? '';
    return <Moved to={PROJECT_NAME.test(named) ? projectSettingsUrl(named) + window.location.hash : `${BASE}/projects`} />;
  }
  if (current === `${BASE}/queues` || current === `${BASE}/queue`) return <LegacyQueue />;
  const view = ADMIN_VIEWS[current];
  if (!view) return <NotFoundPage />;
  return (
    <AdministratorConsole current={current} title={view.title} actions={actions}>
      {notice ? <div className="px-6 pt-4">{notice}</div> : null}
      <view.Page />
    </AdministratorConsole>
  );
}
