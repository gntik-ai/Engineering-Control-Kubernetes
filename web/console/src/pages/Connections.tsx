import {
  Alert,
  Button,
  Card,
  CardBody,
  Checkbox,
  Dialog,
  DialogBody,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  Field,
  FieldDescription,
  FieldLabel,
  Input,
  Link,
  SimpleSelect,
  Textarea,
} from '@gntik-ai/ui';
import { useEffect, useRef, useState } from 'react';
import { apiUrl, postJson, useResource, type ProjectSummary } from '../api';
import { Confirm } from '../confirm';
import { LoadError } from '../parts';
import { connectionsUrl, navigate, recordUrl, setQuery, useLocation, workspaceUrl } from '../router';
import { some } from './ChoiceRun';
import { ConnectionPlan } from './ConnectionPlan';
import { useSubmit } from './ProjectDialogs';
import { Replacements, ServicesCard } from './Services';

type Peer = { name: string; label: string; repository: string };
type Model = { provider: string; model: string };
type Endpoint = Peer & {
  id: string | null;
  kind: string | null;
  number: number | null;
  title: string | null;
};
type Finding = {
  id: string;
  source: Endpoint;
  target: Endpoint;
  action: string;
  origin: string;
  status: string;
  version: string;
  evidence: {
    reason: string;
    title?: string;
    description?: string;
    source_excerpt?: string;
    /** With a judge: its model, whether it made the suggestion too, and where it did
     * not, what it suggested for the same record instead. */
    judge?: { model: string; agreed: boolean; instead?: { action: string; kind: string; title: string }[] };
  };
  proposal: string | null;
};
type Connection = {
  id: string;
  control_id: string;
  budget_held?: boolean;
  peer: Peer;
  relation: string;
  purpose: string;
  status: string;
  checked: string | null;
  detail: string | null;
  archived: boolean;
  counts: Record<string, number>;
  /** What the connection's runs left in their three lists. */
  lists?: { needs_you: number; done: number; created: number };
  model: string | null;
  provider: string | null;
  processed: number;
  total: number;
  readiness: Record<string, Record<string, number>>;
};
type Detail = Connection & {
  owner: string;
  findings: Finding[];
  page: number;
  pages: number;
  total_findings: number;
  pending_issue_links: { count: number; through: string | null };
  pending: { count: number; links: number; proposals: number; texts: number; doubted: number; through: string | null };
  /** How often the judge of the runs made a suggestion too, by what was suggested. */
  judged: (Record<'links' | 'proposals' | 'texts', { asked: number; agreed: number }> & { model: string }) | null;
  history: { at: string; message: string }[];
};
type Listing = { items: Connection[]; models: Model[] };
type LinkResult = { connected: number; stale: number; newer: number };
type AllResult = { links: number; proposals: number; texts: number; stale: number; left: number; newer: number };
const kinds = { epics: 'Epic', stories: 'User Story', issues: 'Issue' };
const listed = (parts: string[]) =>
  parts.length < 2 ? parts.join('') : parts.slice(0, -1).join(', ') + ' and ' + parts[parts.length - 1];
const waits = (p: { links: number; proposals: number; texts: number }) =>
  listed(
    [
      p.links ? some(p.links, 'link', 'links') : '',
      p.proposals ? some(p.proposals, 'proposal of a new record', 'proposals of a new record') : '',
      p.texts ? some(p.texts, 'change to a text', 'changes to a text') : '',
    ].filter(Boolean),
  );
/** What the judge suggested for a record in place of the suggestion it did not make. */
const instead = (given: { action: string; kind: string; title: string }[]) =>
  given.length
    ? ' For this record it suggested instead: ' +
      given
        .map((entry) => {
          const kind = kinds[entry.kind as keyof typeof kinds];
          const named = entry.title ? ` “${entry.title}”` : '';
          return entry.action === 'create'
            ? `a new ${kind ?? 'record'}${named}`
            : entry.action === 'edit'
              ? `a change to${named || ' another record'}`
              : `a link to${named || ' another record'}`;
        })
        .join('; ') +
      '.'
    : ' It suggested nothing for this record.';
/** The judge's agreement, as one sentence: what waits is what is left of it. */
const judgedSaid = (j: NonNullable<Detail['judged']>) => {
  const part = (of: { asked: number; agreed: number }, one: string, many: string) =>
    of.asked ? `${of.agreed} of ${some(of.asked, one, many)}` : '';
  const parts = [
    part(j.links, 'link', 'links'),
    part(j.texts, 'change to a text', 'changes to a text'),
    part(j.proposals, 'new record', 'new records'),
  ].filter(Boolean);
  return (
    `${j.model || 'The judge'}, asked the same without seeing the answers, made ${listed(parts)} too.` +
    (j.links.agreed
      ? ` The ${j.links.agreed === 1 ? 'link' : 'links'} both made ${j.links.agreed === 1 ? 'was' : 'were'} recorded without you, so what waits is mostly what it did not make.`
      : '') +
    (j.texts.asked + j.proposals.asked
      ? ' Two models seldom propose the same new record or the same change to a text: for those, “in doubt” says little.'
      : '')
  );
};
const accepted = (r: AllResult) =>
  r.links + r.proposals + r.texts ? 'Accepted ' + waits(r) + '.' : 'Nothing was accepted.';
const relations: Record<string, string> = {
  depends_on: 'Depends on',
  used_by: 'Used by',
  related: 'Related to',
};
const states: Record<string, string> = {
  queued: 'Preparing the plan',
  planned: 'A plan waits for your word',
  running: 'Carrying out the plan',
  waiting: 'Awaiting planning',
  needs_model: 'Choose a model',
  ready: 'Plan carried out',
  paused: 'Stopped',
  failed: 'Needs attention',
  disconnected: 'Disconnected',
};
const options = (map: Record<string, string>) =>
  Object.entries(map).map(([value, label]) => ({ value, label }));
const base = (project: string) => 'projects/' + encodeURIComponent(project) + '/connections';

function ConnectionEditor({
  project,
  projectLabel,
  choices,
  row,
  close,
  saved,
}: {
  project: string;
  projectLabel: string;
  choices: ProjectSummary[];
  row?: Connection;
  close: () => void;
  saved: (id: string) => void;
}) {
  const [peer, setPeer] = useState(row?.peer.name ?? '');
  const [relation, setRelation] = useState(row?.relation ?? 'depends_on');
  const [purpose, setPurpose] = useState(row?.purpose ?? '');
  const peerLabel = row?.peer.label ?? choices.find((p) => p.project === peer)?.display_name ?? 'the selected project';
  const relationshipHelp = relation === 'related'
    ? `${projectLabel} and ${peerLabel} share work. Both projects show “Related to”.`
    : relation === 'used_by'
      ? `${projectLabel} provides a service or library that ${peerLabel} uses. The other project shows “Depends on ${projectLabel}”.`
      : `${projectLabel} uses a service or library provided by ${peerLabel}. The other project shows “Used by ${projectLabel}”.`;
  const save = useSubmit(
    () =>
      postJson<{ id: string }>(base(project) + (row ? '/' + row.id + '/update' : ''), {
        other: peer,
        relation,
        purpose,
      }),
    (r) => saved(r.id),
  );
  return (
    <Dialog
      open
      onOpenChange={(o) => {
        if (!o) close();
      }}
    >
      <DialogContent size="md">
        <form
          onSubmit={(e) => {
            e.preventDefault();
            if (!save.pending) void save.submit();
          }}
        >
          <DialogHeader>
            <DialogTitle>{row ? 'Edit connection' : 'Connect a project'}</DialogTitle>
          </DialogHeader>
          <DialogBody className="grid gap-3">
            {save.problem && <Alert tone="destructive" title={save.problem} />}
            <Field>
              <FieldLabel>Project</FieldLabel>
              <SimpleSelect
                aria-label="Connected project"
                disabled={!!row}
                value={peer || null}
                onValueChange={(v) => setPeer(v ?? '')}
                items={choices.map((p) => ({ value: p.project, label: p.display_name }))}
                placeholder="Choose a project"
              />
            </Field>
            <Field>
              <FieldLabel>Relationship from this project</FieldLabel>
              <SimpleSelect
                aria-label="Relationship"
                aria-describedby="connection-relationship-help"
                items={options(relations)}
                value={relation}
                onValueChange={(v) => setRelation(v ?? 'depends_on')}
              />
              <FieldDescription id="connection-relationship-help" aria-live="polite">{relationshipHelp}</FieldDescription>
            </Field>
            <Field>
              <FieldLabel>Purpose</FieldLabel>
              <Textarea rows={3} value={purpose} onValueChange={setPurpose} maxLength={4000} />
            </Field>
          </DialogBody>
          <DialogFooter>
            <Button type="button" variant="ghost" onClick={close}>
              Cancel
            </Button>
            <Button type="submit" disabled={!peer} loading={save.pending}>
              Save connection
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

function PickRecord({
  path,
  side,
  kind,
  chosen,
  select,
}: {
  path: string;
  side: string;
  kind: string;
  chosen: string;
  select: (id: string) => void;
}) {
  const [search, setSearch] = useState(''),
    [page, setPage] = useState(1);
  const result = useResource<{ items: { id: string; title: string }[]; more: boolean }>(
    apiUrl(path + '/options', { side, kind, search, page }),
  );
  const label = side === 'source' ? 'Issue in this project' : 'Record in the connected project';
  return (
    <div className="grid gap-2">
      <Input
        aria-label={'Search ' + label}
        placeholder={'Search ' + label.toLowerCase()}
        value={search}
        onValueChange={(v) => {
          setSearch(v);
          setPage(1);
        }}
      />
      <LoadError resource={result} />
      <SimpleSelect
        aria-label={label}
        items={(result.data?.items ?? []).map((i) => ({ value: i.id, label: i.title }))}
        placeholder={label}
        value={chosen || null}
        onValueChange={(v) => select(v ?? '')}
      />
      {(page > 1 || result.data?.more) && (
        <div className="flex gap-2">
          <Button size="sm" variant="ghost" disabled={page === 1} onClick={() => setPage(page - 1)}>
            Previous records
          </Button>
          <Button size="sm" variant="ghost" disabled={!result.data?.more} onClick={() => setPage(page + 1)}>
            More records
          </Button>
        </div>
      )}
    </div>
  );
}

function LinkEditor({
  path,
  initial,
  close,
  saved,
}: {
  path: string;
  initial: string;
  close: () => void;
  saved: () => void;
}) {
  const [issue, setIssue] = useState(initial),
    [kind, setKind] = useState('project'),
    [target, setTarget] = useState(''),
    [reason, setReason] = useState('');
  const save = useSubmit(
    () =>
      postJson(path + '/links', {
        source_id: issue,
        target_kind: kind === 'project' ? null : kind,
        target_id: target || null,
        reason,
      }),
    saved,
  );
  return (
    <Dialog
      open
      onOpenChange={(o) => {
        if (!o) close();
      }}
    >
      <DialogContent size="md">
        <DialogHeader>
          <DialogTitle>Link an issue</DialogTitle>
        </DialogHeader>
        <DialogBody className="grid gap-3">
          {save.problem && <Alert tone="destructive" title={save.problem} />}
          {initial ? (
            <p className="text-sm">Linking the issue selected on the dashboard.</p>
          ) : (
            <PickRecord path={path} side="source" kind="issues" chosen={issue} select={setIssue} />
          )}
          <Field>
            <FieldLabel>Link to</FieldLabel>
            <SimpleSelect
              aria-label="Link to"
              value={kind}
              items={options({ project: 'The connected project', ...kinds })}
              onValueChange={(v) => {
                setKind(v ?? 'project');
                setTarget('');
              }}
            />
          </Field>
          {kind !== 'project' && (
            <PickRecord key={kind} path={path} side="target" kind={kind} chosen={target} select={setTarget} />
          )}
          <Field>
            <FieldLabel>Reason</FieldLabel>
            <Textarea value={reason} onValueChange={setReason} maxLength={2000} />
          </Field>
        </DialogBody>
        <DialogFooter>
          <Button variant="ghost" onClick={close}>
            Cancel
          </Button>
          <Button
            disabled={!issue || (kind !== 'project' && !target)}
            loading={save.pending}
            onClick={() => void save.submit()}
          >
            Save link
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function EndpointLink({ value }: { value: Endpoint }) {
  const label =
    value.label + (value.number ? ' #' + value.number : '') + (value.title ? ' · ' + value.title : '');
  if (value.id && value.kind)
    return (
      <Link href={recordUrl(value.name, value.kind, value.id)} underline="always">
        {label}
      </Link>
    );
  if (value.number)
    return (
      <Link
        href={'https://github.com/' + value.repository + '/issues/' + value.number}
        target="_blank"
        rel="noreferrer"
      >
        {label}
      </Link>
    );
  return <span>{label}</span>;
}

function FindingRow({
  f,
  path,
  reload,
  archived,
  connecting,
}: {
  f: Finding;
  path: string;
  reload: () => void;
  archived: boolean;
  connecting: boolean;
}) {
  const [busy, setBusy] = useState(false),
    [problem, setProblem] = useState('');
  const locked = busy || (connecting && f.action === 'link');
  async function decide(accept: boolean) {
    if (locked) return;
    setBusy(true);
    setProblem('');
    try {
      await postJson(path + '/findings/' + f.id, { accept, version: f.version });
      reload();
    } catch (e) {
      setProblem(e instanceof Error ? e.message : 'Review failed.');
    } finally {
      setBusy(false);
    }
  }
  return (
    <li className="grid gap-2 border-b border-border py-3 text-sm">
      <div className="font-medium">
        <EndpointLink value={f.source} /> → <EndpointLink value={f.target} />
      </div>
      <p>
        {f.action === 'create'
          ? 'Missing ' + kinds[f.target.kind as keyof typeof kinds]
          : f.action === 'edit'
            ? 'Suggested edit'
            : 'Cross-project link'}{' '}
        ·{' '}
        {f.origin === 'reference'
          ? 'GitHub reference'
          : f.origin === 'manual'
            ? 'Manual'
            : 'Model suggestion'}{' '}
        · {f.status}
      </p>
      {f.evidence.judge && (
        <p className="text-sm">
          {f.evidence.judge.agreed
            ? `${f.evidence.judge.model}, asked the same without seeing this, suggested it too.`
            : `In doubt: ${f.evidence.judge.model}, asked the same without seeing this, did not suggest it.` +
              (f.evidence.judge.instead ? instead(f.evidence.judge.instead) : '')}
        </p>
      )}
      <p className="break-words">{f.evidence.reason}</p>
      {f.evidence.source_excerpt && (
        <blockquote className="border-s-2 ps-2 text-muted-foreground">{f.evidence.source_excerpt}</blockquote>
      )}
      {f.evidence.description && (
        <details>
          <summary className="cursor-pointer">Proposed text</summary>
          <p className="whitespace-pre-wrap">
            {f.evidence.title}
            {'\n'}
            {f.evidence.description}
          </p>
        </details>
      )}
      {f.proposal && f.target.kind && (
        <Link href={workspacePlanningUrl(f.target.name, f.target.kind)}>
          Review the proposal in {f.target.label}
        </Link>
      )}
      {problem && <Alert tone="destructive" title={problem} />}
      {!archived && f.status === 'pending' && (
        <div className="flex gap-2">
          <Button size="sm" loading={busy} disabled={locked} onClick={() => void decide(true)}>
            {f.action === 'create'
              ? 'Send to project as proposal'
              : f.action === 'edit'
                ? 'Approve local edit'
                : 'Approve link'}
          </Button>
          <Button size="sm" variant="ghost" disabled={locked} onClick={() => void decide(false)}>
            Dismiss
          </Button>
        </div>
      )}
      {!archived && f.action === 'link' && f.status === 'approved' && (
        <div>
          <Button size="sm" variant="ghost" disabled={locked} onClick={() => void decide(false)}>
            Remove link
          </Button>
        </div>
      )}
    </li>
  );
}
const workspacePlanningUrl = (project: string, kind: string) =>
  workspaceUrl(project) + '?tab=' + encodeURIComponent(kind);

function ConnectionDetail({
  project,
  projects,
  id,
  models,
  refresh,
}: {
  project: string;
  projects: ProjectSummary[];
  id: string;
  models: Model[];
  refresh: () => void;
}) {
  const { query } = useLocation(),
    issue = query.get('issue') ?? '';
  const path = base(project) + '/' + id;
  const [status, setStatus] = useState(''),
    [page, setPage] = useState(1);
  // The page stays as it is while another page of the list is fetched: only the list changes.
  const data = useResource<Detail>(apiUrl(path, { status, page }), 4000, { keepPreviousData: true });
  const c = data.data;
  const issueLinks = c?.pending_issue_links;
  const [linkResult, setLinkResult] = useState<LinkResult | null>(null);
  const [allResult, setAllResult] = useState<AllResult | null>(null);
  const [doubted, setDoubted] = useState(false);
  const [open, setOpen] = useState(false);
  const [turning, setTurning] = useState(false);
  const list = useRef<HTMLDivElement>(null);
  const turned = useRef<number | null>(null);
  const turn = (to: number, filter = status) => {
    turned.current = data.fetchedAt;
    setTurning(true);
    setStatus(filter);
    setPage(to);
  };
  useEffect(() => {
    // Until the list that was asked for is here, or could not be fetched.
    if (!turning || data.loading || (!data.error && data.fetchedAt === turned.current)) return;
    setTurning(false);
    // Whoever turned the page from under the list reads the next one from its top.
    const top = list.current?.getBoundingClientRect().top ?? 0;
    if (top < 0) list.current?.scrollIntoView({ block: 'start' });
  }, [turning, data.loading, data.fetchedAt, data.error]);
  const [editor, setEditor] = useState<'settings' | 'link' | 'disconnect' | 'accept' | null>(issue ? 'link' : null);
  const reload = () => {
    data.reload();
    refresh();
  };
  const connectAll = useSubmit(
    () => {
      setLinkResult(null);
      setAllResult(null);
      return postJson<LinkResult>(path + '/links/approve-all', {
        through: issueLinks?.through,
      });
    },
    (result) => {
      setLinkResult(result);
      if (status === 'pending') setPage(1);
      reload();
    },
  );
  const close = () => {
    setEditor(null);
    if (issue) setQuery({ issue: null });
  };
  return (
    <section className="grid min-w-0 grid-cols-1 gap-4">
      <div>
        <Link href={connectionsUrl(project)}>All connections</Link>
      </div>
      <LoadError resource={data} />
      {c && (
        <>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 className="text-xl font-semibold">
              {relations[c.relation]} {c.peer.label}
            </h2>
            {!c.archived && (
              <div className="flex flex-wrap gap-1">
                <Button variant="secondary" size="sm" onClick={() => setEditor('settings')}>
                  Edit connection
                </Button>
                <Button size="sm" variant="ghost" onClick={() => setEditor('disconnect')}>
                  Disconnect
                </Button>
              </div>
            )}
          </div>
          {c.purpose && <p className="max-w-prose whitespace-pre-wrap">{c.purpose}</p>}
          <p role="status" className="text-sm text-muted-foreground">
            {c.budget_held && ['running', 'queued'].includes(c.status) ? 'Waiting for review tokens' : states[c.status] ?? c.status}
            {Object.entries(c.readiness)
              .map(
                ([p, counts]) =>
                  ` · ${projects.find((it) => it.project === p)?.display_name ?? p}: ${some(counts.epics ?? 0, 'Epic', 'Epics')}, ${some(counts.stories ?? 0, 'User Story', 'User Stories')}, ${some(counts.issues ?? 0, 'Issue', 'Issues')}`,
              )
              .join('')}
            {c.checked ? ` · read ${new Date(c.checked).toLocaleString()}` : ''}. What the models are asked is charged to{' '}
            {projects.find((p) => p.project === c.owner)?.display_name ?? c.owner}.
          </p>
          {!c.archived && <Replacements project={project} connection={id} />}
          <ConnectionPlan path={path} connection={c} models={models} reload={reload} />
          <details open={open} onToggle={(event) => setOpen(event.currentTarget.open)}>
            <summary className="cursor-pointer font-medium">
              Every link and proposal of this connection ({c.total_findings}
              {status ? '' : c.pending.count ? ', of which ' + some(c.pending.count, 'waits', 'wait') + ' for you' : ', none waiting for you'})
            </summary>
            <div ref={list} className="grid scroll-mt-4 gap-3 pt-3">
          <div className="flex flex-wrap items-center gap-2">
            <h3 className="me-auto font-semibold">Links and proposals</h3>
            <SimpleSelect
              aria-label="Filter review status"
              value={status || 'all'}
              items={options({
                all: 'All decisions',
                pending: 'Pending review',
                approved: 'Approved',
                dismissed: 'Dismissed',
                outdated: 'Outdated',
              })}
              onValueChange={(v) => turn(1, v === 'all' ? '' : (v ?? ''))}
            />
            {!c.archived && (!status || status === 'pending') && c.pending.count > 0 && (
              <Button
                size="sm"
                title="Accept everything that waits, on every page of this connection"
                disabled={connectAll.pending}
                onClick={() => {
                  setDoubted(false);
                  setEditor('accept');
                }}
              >
                Accept all pending ({c.pending.count})
              </Button>
            )}
            {!c.archived && (!status || status === 'pending') && issueLinks && issueLinks.count > 0 && (
              <Button
                size="sm"
                variant="secondary"
                title="Connect pending issue links on every page of this connection"
                loading={connectAll.pending}
                disabled={connectAll.pending}
                onClick={() => void connectAll.submit()}
              >
                Connect all issue links ({issueLinks.count})
              </Button>
            )}
            {!c.archived && (
              <Button size="sm" variant="secondary" onClick={() => setEditor('link')}>
                Link an issue
              </Button>
            )}
          </div>
          {c.judged && <p className="text-sm text-muted-foreground">{judgedSaid(c.judged)}</p>}
          {connectAll.problem && <Alert tone="destructive" title={connectAll.problem} />}
          {linkResult && (
            <p role="status" className="text-sm">
              Connected {linkResult.connected} issue {linkResult.connected === 1 ? 'link.' : 'links.'}
              {linkResult.stale > 0 &&
                ` Evidence changed for ${linkResult.stale} ${linkResult.stale === 1 ? 'link' : 'links'}. Prepare the plan again to review them.`}
              {linkResult.newer > 0 &&
                ` ${linkResult.newer} new or updated ${linkResult.newer === 1 ? 'link is' : 'links are'} pending review.`}
            </p>
          )}
          {allResult && (
            <p role="status" className="text-sm">
              {accepted(allResult)}
              {allResult.left > 0 &&
                ` ${some(allResult.left, 'is', 'are')} in doubt and left for you to read.`}
              {allResult.stale > 0 &&
                ` ${some(allResult.stale, 'was', 'were')} left waiting: what ${allResult.stale === 1 ? 'it was' : 'they were'} proposed about changed since. Prepare the plan again to review ${allResult.stale === 1 ? 'it' : 'them'}.`}
              {allResult.newer > 0 &&
                ` ${some(allResult.newer, 'has', 'have')} arrived or changed since you looked, and ${allResult.newer === 1 ? 'waits' : 'wait'} for review.`}
            </p>
          )}
          {c.findings.length ? (
            <ul aria-busy={turning} className={turning ? 'opacity-60 transition-opacity' : 'transition-opacity'}>
              {c.findings.map((f) => (
                <FindingRow
                  key={f.id}
                  f={f}
                  path={path}
                  reload={reload}
                  archived={c.archived}
                  connecting={connectAll.pending}
                />
              ))}
            </ul>
          ) : (
            <p className="text-sm text-muted-foreground">No links or proposals match this view.</p>
          )}
          {c.pages > 1 && (
            <div className="flex items-center gap-2">
              <Button size="sm" disabled={turning || c.page === 1} onClick={() => turn(c.page - 1)}>
                Previous
              </Button>
              <span aria-live="polite">
                {c.page} / {c.pages}
              </span>
              <Button size="sm" disabled={turning || c.page === c.pages} onClick={() => turn(c.page + 1)}>
                Next
              </Button>
            </div>
          )}
            </div>
          </details>
          <details>
            <summary className="cursor-pointer font-medium">Recent history</summary>
            <ul className="grid gap-1 py-2 text-sm">
              {c.history.map((e, i) => (
                <li key={i}>
                  {new Date(e.at).toLocaleString()} · {e.message}
                </li>
              ))}
            </ul>
          </details>
          {editor === 'settings' && (
            <ConnectionEditor
              project={project}
              projectLabel={projects.find((p) => p.project === project)?.display_name ?? project}
              choices={projects}
              row={c}
              close={close}
              saved={() => {
                close();
                reload();
              }}
            />
          )}
          {editor === 'link' && (
            <LinkEditor
              path={path}
              initial={issue}
              close={close}
              saved={() => {
                close();
                reload();
              }}
            />
          )}
          {editor === 'accept' && (
            <Confirm
              title={'Accept all ' + c.pending.count + ' that wait?'}
              about={
                <>
                  On every page of this connection: {waits(c.pending)}. A link is recorded. A proposed record goes to the
                  planning tables of the project it is for, where it still waits for approval before anything reaches
                  GitHub. A changed text is written to the record. Each is checked first as when it is accepted alone:
                  what changed since it was proposed is left waiting and counted.
                </>
              }
              action={
                'Accept ' + (doubted ? c.pending.count : c.pending.count - c.pending.doubted)
              }
              disabled={!doubted && c.pending.count === c.pending.doubted}
              run={() =>
                postJson<AllResult>(path + '/findings/approve-all', { through: c.pending.through, doubted })
              }
              onClose={close}
              onDone={(result) => {
                setLinkResult(null);
                setAllResult(result as AllResult);
                turn(1);
                reload();
              }}
            >
              {c.pending.doubted > 0 && (
                <label className="flex items-start gap-2 text-sm">
                  <Checkbox checked={doubted} onCheckedChange={(checked) => setDoubted(checked === true)} />
                  <span>
                    Also the {c.pending.doubted} in doubt, which the judge did not suggest too. Without this they stay
                    first in the list for you to read.
                  </span>
                </label>
              )}
            </Confirm>
          )}
          {editor === 'disconnect' && (
            <Confirm
              title={'Disconnect ' + c.peer.label + '?'}
              about="This archives the relationship and its links. Both projects keep their planning records."
              action="Disconnect"
              destructive
              run={() => postJson(path + '/disconnect')}
              onClose={close}
              onDone={() => {
                refresh();
                navigate(connectionsUrl(project));
              }}
            />
          )}
        </>
      )}
    </section>
  );
}

export function ConnectionsPage({
  project,
  projects,
}: {
  project: ProjectSummary;
  projects: ProjectSummary[];
}) {
  const name = project.project,
    { query } = useLocation(),
    id = query.get('connection'),
    issue = query.get('issue');
  const data = useResource<Listing>(apiUrl(base(name)), 6000);
  const [create, setCreate] = useState(false);
  const items = data.data?.items ?? [];
  const available = projects.filter(
    (p) => p.project !== name && !items.some((c) => c.peer.name === p.project && !c.archived),
  );
  const href = (key: string) =>
    connectionsUrl(name, key) + (issue ? '&issue=' + encodeURIComponent(issue) : '');
  return (
    <div className="grid min-w-0 grid-cols-1 gap-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h1 className="text-2xl font-semibold">Connections</h1>
        {!id && (
          <Button disabled={!available.length} onClick={() => setCreate(true)}>
            Connect a project
          </Button>
        )}
      </div>
      <LoadError resource={data} />
      {id ? (
        <ConnectionDetail
          key={id}
          id={id}
          project={name}
          projects={projects}
          models={data.data?.models ?? []}
          refresh={data.reload}
        />
      ) : (
        <>
          {issue && <p>Choose the connected project for this issue.</p>}
          {data.data && !items.some((c) => !c.archived) && (
            <p className="text-sm">This project has no active connections.</p>
          )}
          {items
            .filter((c) => !c.archived)
            .map((c) => (
              <Card key={c.id}>
                <CardBody className="grid gap-1">
                  <Link className="font-semibold" href={href(c.id)}>
                    {relations[c.relation]} {c.peer.label}
                  </Link>
                  <p className="text-sm">
                    {c.budget_held && ['running', 'queued'].includes(c.status) ? 'Waiting for review tokens' : states[c.status] ?? c.status} · {c.counts.approved ?? 0} links and proposals approved ·{' '}
                    {c.lists?.needs_you ?? 0} need you
                  </p>
                  {c.purpose && <p className="line-clamp-2 text-sm text-muted-foreground">{c.purpose}</p>}
                </CardBody>
              </Card>
            ))}
          <ServicesCard project={name} />
          {items.some((c) => c.archived) && (
            <details>
              <summary className="cursor-pointer">Disconnected projects</summary>
              {items
                .filter((c) => c.archived)
                .map((c) => (
                  <p key={c.id}>
                    <Link href={connectionsUrl(name, c.id)}>{c.peer.label}</Link>
                  </p>
                ))}
            </details>
          )}
        </>
      )}
      {create && (
        <ConnectionEditor
          project={name}
          projectLabel={project.display_name}
          choices={available}
          close={() => setCreate(false)}
          saved={(key) => {
            setCreate(false);
            data.reload();
            navigate(href(key));
          }}
        />
      )}
    </div>
  );
}
