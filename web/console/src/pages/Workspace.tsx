import {
  Button,
  EmptyState,
  Link,
  Logo,
  NavList,
  Page,
  SidebarLayout,
  Skeleton,
  WorkspaceSwitcher,
  type NavGroup,
} from '@gntik-ai/ui';
import { ClipboardList, ListTree, FileCheck, Workflow, ListTodo, Bot, Terminal, FolderKanban, Inbox as InboxIcon, KeyRound, LayoutDashboard, Play, Sparkles, ListOrdered, Network, Plus, Bug, Settings, SlidersHorizontal } from '@gntik-ai/icons';
import { useEffect, useState, type ReactNode } from 'react';
import { CHANGED, apiUrl, useResource, type Inbox } from '../api';
import { LoadError, RefreshButton, usePageTitle, useProjects } from '../parts';
import { ADMIN, BACKLOG, BASE, RUNS, RouterLink, inboxUrl, projectSettingsUrl, rememberProject, statsUrl, automationUrl, isAutomation, type AutomationView, accountsUrl, connectionsUrl, navigate, queueUrl, bugsUrl, workspaceUrl, reviewUrl, reviewViews, isReviewView, type ReviewView } from '../router';
import { ProjectSupervisor } from './ProjectSupervisor';
import { ProjectSettings } from './Project';
import { SupervisorPage } from './Supervisor';
import { InboxPage } from './Inbox';
import { RunPage, RunsPage } from './Runs';
import { BacklogPage } from './Backlog';
import { StatsPage } from './Stats';
import { AccountsPage } from './Accounts';
import { ConnectionsPage } from './Connections';
import { NewProjectDialog } from './ProjectDialogs';
import { ProjectQueue } from './ProjectQueue';
import { BugsPage } from './Bugs';
import { AutomationPage } from './Automation';
import { WorkspaceTabs } from './WorkspaceTabs';
import { Documents } from './Documents';
import { Measurements } from './Measurements';
import { ReviewSettings } from './ReviewSettings';
import { Anchor, useAnchor } from './Anchor';
import { OrganizeBefore } from './OrganizeBefore';
import { ReviewCounts } from './ReviewCounts';
import { Organize } from './Organize';
import { Coverage, OnGitHub } from './Coverage';
import { ByItself } from './ByItself';
import { WorkspaceImport } from './WorkspaceImport';

const automationTitles = { flows: 'Flows', flow: 'Flow designer', operations: 'Operations', assignments: 'Flow assignment', agents: 'Agents', commands: 'Commands' };
const reviewMenu = {
  organize: { label: 'Organize', icon: ListTree },
  coverage: { label: 'Coverage', icon: FileCheck },
  settings: { label: 'Settings', icon: SlidersHorizontal },
};
export function ProjectWorkspace({
  name,
  view,
  global = false,
  actions,
  notice,
}: {
  name: string;
  view: 'dashboard' | 'supervisor' | 'supervisor-settings' | 'queue' | 'bugs' | 'general' | 'connections' | 'accounts' | 'stats' | 'inbox' | 'runs' | 'run' | 'backlog' | AutomationView | ReviewView;
  global?: boolean;
  actions: ReactNode;
  notice: ReactNode;
}) {
  const projects = useProjects(15_000);
  const [creating, setCreating] = useState(false);
  const items = projects.data?.items ?? [];
  const defaultName = projects.data?.default_project;
  const project = items.find((item) => item.project === name) ?? (global
    ? items.find((item) => item.project === defaultName) ?? items[0]
    : undefined);
  const context = global ? project?.project : name;
  // A page for all projects opened without a project in its address stays beside this one.
  const shown = project?.project;
  useEffect(() => {
    if (shown) rememberProject(shown);
  }, [shown]);
  // What waits for the administrator, in every project: counted beside the Inbox, and
  // counted again on every move and after what was just done on a page.
  const inbox = useResource<Inbox>(apiUrl('inbox'), 60_000);
  const { reload: recount } = inbox;
  useEffect(() => recount(), [view, name, recount]);
  useEffect(() => {
    window.addEventListener(CHANGED, recount);
    return () => window.removeEventListener(CHANGED, recount);
  }, [recount]);
  const waiting = inbox.data?.total ?? 0;
  const dashboardHref = context ? workspaceUrl(context) : BASE;
  const accountHref = accountsUrl(context);
  const projectTitle = project?.display_name ?? name;
  const titles = {
    dashboard: project?.display_name ?? 'Projects',
    supervisor: 'Supervisor · ' + projectTitle,
    'supervisor-settings': 'Supervisor · Global settings',
    queue: 'Queue · ' + projectTitle,
    bugs: 'Bugs · ' + projectTitle,
    general: 'General · ' + projectTitle,
    connections: 'Connections · ' + projectTitle,
    accounts: 'Accounts · Global settings',
    stats: 'Stats · Global settings',
    inbox: 'Inbox',
    runs: 'Runs',
    run: 'Run',
    backlog: 'Backlog',
    ...automationTitles,
  };
  usePageTitle(isReviewView(view) ? reviewMenu[view].label + ' · ' + projectTitle : titles[view]);
  // A row of the list of what waits leads to one panel of a view: it is brought into view.
  useAnchor(view + '/' + name + '/' + String(!!project));

  const menu = (owner?: string) => (['flows', 'operations', 'assignments', 'agents', 'commands'] as const)
    .filter((v) => owner || v !== 'assignments')
    .map((v) => ({ label: automationTitles[v], href: automationUrl(v, owner, context), icon: { flows: Workflow, operations: ListTodo, assignments: Network, agents: Bot, commands: Terminal }[v] }));
  const primary: NavGroup = { items: [{ label: 'Dashboard', href: dashboardHref, icon: LayoutDashboard }] };
  const groups = [primary];
  if (context) {
    primary.items.push({label: 'Supervisor', href: workspaceUrl(context) + '/supervisor', icon: Sparkles});
    primary.items.push({ label: 'Queue', href: queueUrl(context), icon: ListOrdered });
    primary.items.push({ label: 'Bugs', href: bugsUrl(context), icon: Bug });
    groups.push({
      id: 'project-reviews',
      label: 'Reviews',
      collapsible: true,
      defaultOpen: true,
      // Beside each page: how many cases wait for the administrator there.
      items: reviewViews.map(page => ({ ...reviewMenu[page], href: reviewUrl(context, page), badge: page === 'settings' ? undefined : <ReviewCounts project={context} page={page} /> })),
    });
    groups.push({
      id: 'project-engine',
      label: 'Engine',
      collapsible: true,
      defaultOpen: true,
      items: menu(context),
    });
    groups.push({
      id: 'project-settings',
      label: 'Project settings',
      collapsible: true,
      defaultOpen: true,
      items: [{ label: 'General', href: projectSettingsUrl(context), icon: Settings }, { label: 'Connections', href: connectionsUrl(context), icon: Network }],
    });
  }
  groups.push({
    id: 'global-settings',
    label: 'Global settings',
    collapsible: true,
    defaultOpen: true,
    items: [{ label: 'Inbox', href: inboxUrl(context), icon: InboxIcon, badge: waiting > 0 ? waiting.toLocaleString('en') : undefined }, { label: 'Runs', href: RUNS, icon: Play }, { label: 'Backlog', href: BACKLOG, icon: ClipboardList }, { label: 'Accounts', href: accountHref, icon: KeyRound }, {label:'Stats',href:statsUrl(context), icon:LayoutDashboard}, {label:'Supervisor',href: BASE+'/settings/supervisor'+(context?'?'+new URLSearchParams({project:context}):''),icon:Sparkles}, ...menu()],
  });
  function viewUrl(projectName: string) {
    if (isReviewView(view)) return reviewUrl(projectName, view);
    if (isAutomation(view)) return automationUrl(view === 'flow' ? 'flows' : view, global ? undefined : projectName, projectName);
    switch (view) {
      case 'supervisor': return workspaceUrl(projectName)+'/supervisor';
      case 'supervisor-settings': return BASE+'/settings/supervisor'+(projectName?'?'+new URLSearchParams({project:projectName}):'');
      case 'stats': return statsUrl(projectName);
      case 'accounts': return accountsUrl(projectName);
      case 'inbox': return inboxUrl(projectName);
      // The list of runs is for all projects; a project in its address narrows it to that one.
      case 'runs': case 'run': return RUNS;
      // So is the backlog: every project's items, or one project's.
      case 'backlog': return BACKLOG;
      case 'queue': return queueUrl(projectName);
      case 'bugs': return bugsUrl(projectName);
      case 'general': return projectSettingsUrl(projectName);
      case 'connections': return connectionsUrl(projectName);
      case 'dashboard': return projectName ? workspaceUrl(projectName) : BASE;
    }
  }

  return (
    <SidebarLayout
      fullScreen
      mainId="console-main"
      collapseMode="rail"
      collapsible
      storageKey="engineering-project-sidebar"
      sidebarLabel="Project navigation"
      sidebarHeader={({ collapsed }) => <Logo size={26} wordmark={!collapsed} />}
      sidebar={({ collapsed, closeDrawer }) => (
        <NavList
          collapsed={collapsed}
          onNavigate={closeDrawer}
          label="Project navigation"
          currentHref={viewUrl(context ?? '')}
          groups={groups}
        />
      )}
      topbar={
        <div className="flex min-w-0 flex-1 items-center gap-1 sm:gap-2">
          {items.length ? (
            <div className="w-30 sm:w-56">
              <WorkspaceSwitcher
                className="w-full max-sm:gap-1 max-sm:pe-1.5 [&>svg]:ms-auto"
                label="Switch project"
                searchPlaceholder="Find a project"
                createLabel="New project"
                currentId={project?.project ?? ''}
                workspaces={items.map((item) => ({
                  id: item.project,
                  name: item.display_name,
                  meta: item.project === defaultName ? 'Default project' : item.source_repository,
                }))}
                onSelect={(item) => navigate(view === 'connections' ? workspaceUrl(item.id) : view === 'runs' || view === 'run' ? RUNS + '?' + new URLSearchParams({ project: item.id }) : view === 'backlog' ? BACKLOG + '?' + new URLSearchParams({ project: item.id }) : viewUrl(item.id))}
                onCreate={() => setCreating(true)}
              />
            </div>
          ) : (
            <Logo size={26} wordmark={false} />
          )}
          <div className="ms-auto flex items-center gap-1 sm:gap-2">
            <Link
              href={ADMIN}
              className="max-w-24 text-center text-xs leading-tight sm:max-w-none sm:text-sm"
            >
              Administrator Console
            </Link>
            {actions}
          </div>
        </div>
      }
    >
      {notice && <div className="px-6 pt-4">{notice}</div>}
      {view === 'inbox' ? <InboxPage /> : view === 'runs' ? <RunsPage /> : view === 'run' ? <RunPage /> : view === 'backlog' ? <BacklogPage /> : view === 'supervisor-settings' ? <SupervisorPage/> : view === 'stats' ? <StatsPage /> : view === 'accounts' ? <AccountsPage /> : view === 'general' && project ? <ProjectSettings key={project.project} name={project.project} /> : isAutomation(view) && (global || project) ? <AutomationPage key={(global ? 'global' : name) + '/' + view} view={view} project={global ? undefined : name} /> : (
        <Page width="wide">
          <LoadError resource={projects} />
          {project ? (
            view === 'supervisor' ? <ProjectSupervisor key={name} project={project.project} projects={items} /> : view === 'queue' ? <ProjectQueue key={name} project={name} /> : view === 'bugs' ? <BugsPage key={name} project={name} /> : view === 'connections' ? (
              <ConnectionsPage key={project.project} project={project} projects={items} />
            ) : isReviewView(view) ? (
              <div className="grid min-w-0 gap-5" key={project.project}>
                <h1 className="text-2xl font-semibold tracking-tight">{reviewMenu[view].label}</h1>
                {view === 'organize' && <Organize project={project.project} />}
                {view === 'coverage' && <Coverage project={project.project} />}
                {view === 'coverage' && <ByItself project={project.project} kind="coverage" />}
                {view === 'organize' && <OrganizeBefore project={project.project} />}
                {view === 'coverage' && (
                  <Anchor id="first-plan">
                    <div className="grid min-w-0 gap-5">
                      <h2 className="pt-2 text-lg font-semibold tracking-tight text-foreground">The first plan, from the repository</h2>
                      <p className="max-w-prose text-sm text-muted-foreground">
                        A project with no plan gets its first one here: the repository and its issues are read, and Epics, User Stories and Issues are proposed for you to approve. What you approve is the plan the number above is measured against.
                      </p>
                      <OnGitHub project={project.project} />
                      <WorkspaceImport project={project.project} repository={project.repository_url} onApproved={projects.reload} />
                    </div>
                  </Anchor>
                )}
                {view === 'coverage' && (
                  <Anchor id="documents">
                    <div className="grid min-w-0 gap-5">
                      <h2 className="pt-2 text-lg font-semibold tracking-tight text-foreground">The documents, and what changed in them</h2>
                      <Documents project={project.project} />
                    </div>
                  </Anchor>
                )}
                {view === 'settings' && <ReviewSettings project={project.project} />}
                {view === 'settings' && (
                  <details id="how-well-it-works" className="scroll-mt-20 rounded-xl border border-border bg-card p-5" open={window.location.hash === '#how-well-it-works'}>
                    <summary className="cursor-pointer text-base font-semibold text-foreground">How well it works</summary>
                    <p className="pt-2 text-sm text-muted-foreground">
                      The measurements behind the checks: how often the right parent is found, the pairs you judge to teach it, what the scorer would have done, and the trials of other models and of judges. Nothing here changes the plan.
                    </p>
                    <div className="grid min-w-0 gap-5 pt-4">
                      <Measurements project={project.project} />
                    </div>
                  </details>
                )}
              </div>
            ) : <WorkspaceTabs key={project.project} project={project} />
          ) : projects.loading ? (
            <Skeleton className="h-36 w-full" />
          ) : projects.error ? (
            <div>
              <RefreshButton resource={projects} />
            </div>
          ) : items.length ? (
            <EmptyState
              icon={FolderKanban}
              title="Project unavailable"
              description="Choose a project from the switcher."
              primaryAction={
                defaultName ? (
                  <Button render={<RouterLink href={workspaceUrl(defaultName)} />}>Open default project</Button>
                ) : undefined
              }
            />
          ) : (
            <EmptyState
              icon={FolderKanban}
              title="No projects yet"
              primaryAction={
                <Button icon={Plus} onClick={() => setCreating(true)}>
                  New project
                </Button>
              }
            />
          )}
        </Page>
      )}
      <NewProjectDialog
        open={creating}
        onOpenChange={setCreating}
        onSaved={({ project }) => {
          projects.reload();
          navigate(reviewUrl(project, 'coverage') + '?import=1#first-plan');
        }}
      />
    </SidebarLayout>
  );
}
