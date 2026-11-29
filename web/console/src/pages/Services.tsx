import {
  Alert,
  Badge,
  Button,
  Card,
  CardBody,
  CardHeader,
  CardTitle,
  Field,
  FieldDescription,
  FieldLabel,
  Input,
  Link,
  Pagination,
  SimpleSelect,
  Textarea,
} from '@gntik-ai/ui';
import { useState } from 'react';
import { ApiError, apiUrl, postJson, useResource } from '../api';
import { Confirm } from '../confirm';
import { IssueRef, LoadError, When } from '../parts';
import { recordUrl } from '../router';
import { some, whole } from './ChoiceRun';
import { Carrying } from './ServiceCarry';
import { MigrationPlan } from './ServicePlan';
import { Retiring } from './ServiceRetire';
import { Sorting } from './ServiceSort';

interface Replacement {
  id: string;
  connection: string;
  service: { id: string; name: string };
  in_project: string;
  by_project: string;
  by_service: string | null;
  extent: 'all' | 'part';
  capabilities: string;
  stage: string;
  says: string;
  /** What the stage means for work on the old service. */
  allows: string;
  cutover_on: string | null;
  /** While it is frozen: the severities of the bugs that still go on. */
  bug_severities: string[];
  note: string;
}
interface Service {
  id: string;
  name: string;
  kind: 'component' | 'platform';
  aliases: string[];
  paths: string[];
  /** What says it is installed, read from the files that deploy the project. */
  found?: Evidence[];
  /** A later reading no longer finds it. */
  gone?: boolean;
  replacement: Replacement | null;
}
interface Proposed {
  name: string;
  kind: 'component' | 'platform';
  aliases: string[];
  paths: string[];
  why: string;
}
interface Evidence {
  repository: string;
  source: 'helm' | 'compose' | 'kustomize';
  file: string;
  how: string;
  as: string;
  /** Whether the chart's own values turn it on, where they say. */
  enabled: boolean | null;
  version: string | null;
}
interface Deployment {
  /** The repository you named for the deployment; none when the platform looks by itself. */
  repository: string | null;
  state: 'never' | 'read' | 'failed';
  detail: string | null;
  read_at: string | null;
  sources: { repository: string; branch: string; commit: string; files: number; services: number }[];
  own: string;
}
interface Listing {
  services: Service[];
  proposed: Proposed[];
  deployment: Deployment;
  replacements: Replacement[];
}
interface Group {
  group: string;
  label: string;
  expected: string;
  count: number;
  in_title: number;
}
interface Stage {
  stage: string;
  says: string;
  allows: string;
}
interface OfConnection {
  replacements: (Replacement & { touches: Group[] })[];
  services: { id: string; name: string; project: string; by_project: string }[];
  stages: Stage[];
}
interface Touched {
  label: string;
  project: string;
  items: {
    id: string;
    kind: string;
    title: string;
    number: number | null;
    url: string | null;
    closed: boolean;
    where: 'title' | 'text' | 'folder' | 'link';
    excerpt: string;
    /** What you said it is to the old service, how it stands by that and by the stage, and why. */
    marked_as?: string;
    mark?: string | null;
    /** Who said it: you, or two models that agreed. */
    said_by?: string | null;
    stands?: 'held' | 'goes_on' | 'may' | 'none';
    stands_says?: string;
    why?: string;
  }[];
  marks?: { mark: string; says: string }[];
  total: number;
  page: number;
  pages: number;
}

const said = (error: unknown) =>
  error instanceof ApiError ? error.message : 'The change could not be made. Try again.';
const KIND = { component: 'The project builds it', platform: 'The project runs on it' };
const STANDS_TONE = { held: 'warning', goes_on: 'success', may: 'info', none: 'neutral' } as const;
const SEVERITIES = ['critical', 'high', 'medium', 'low'];
/** No word of the administrator's on a record. */
const NOTHING = 'nothing';
const WHERE = { title: 'in its title', text: 'in its text', folder: 'in its folder', link: 'by an approved link' };
const split = (text: string) =>
  text
    .split(',')
    .map((entry) => entry.trim())
    .filter(Boolean);

/** How one service is named and where it lives, as a form. */
function ServiceForm({
  start,
  fixedName,
  doing,
  onSave,
  onCancel,
}: {
  start: { name: string; kind: 'component' | 'platform'; aliases: string[]; paths: string[] };
  fixedName: boolean;
  doing: string;
  onSave: (body: Record<string, unknown>) => Promise<unknown>;
  onCancel: () => void;
}) {
  const [name, setName] = useState(start.name);
  const [kind, setKind] = useState(start.kind);
  const [aliases, setAliases] = useState(start.aliases.join(', '));
  const [paths, setPaths] = useState(start.paths.join(', '));
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const save = () => {
    setBusy(true);
    setProblem(null);
    onSave({ name, kind, aliases: split(aliases), paths: split(paths) })
      .catch((error: unknown) => setProblem(said(error)))
      .finally(() => setBusy(false));
  };
  return (
    <div className="grid max-w-2xl gap-3 rounded-lg border border-border p-3">
      <Field>
        <FieldLabel htmlFor="service-name">Name</FieldLabel>
        <Input id="service-name" value={name} onValueChange={setName} maxLength={80} disabled={fixedName} />
      </Field>
      <Field>
        <FieldLabel>What it is</FieldLabel>
        <SimpleSelect
          aria-label="What it is"
          value={kind}
          items={[
            { value: 'platform', label: KIND.platform },
            { value: 'component', label: KIND.component },
          ]}
          onValueChange={(next) => setKind(next === 'component' ? 'component' : 'platform')}
        />
      </Field>
      <Field>
        <FieldLabel htmlFor="service-aliases">The words that name it</FieldLabel>
        <Input id="service-aliases" value={aliases} onValueChange={setAliases} maxLength={600} />
        <FieldDescription>
          Separated by commas. A record or a document is found by any of them, as a word of its own and in any case:
          &ldquo;knative&rdquo; is not found in &ldquo;knativex&rdquo;.
        </FieldDescription>
      </Field>
      <Field>
        <FieldLabel htmlFor="service-paths">Where it lives in the repository (optional)</FieldLabel>
        <Input id="service-paths" value={paths} onValueChange={setPaths} maxLength={600} />
        <FieldDescription>Folders, separated by commas: charts/knative-serving, apps/fn-runtime.</FieldDescription>
      </Field>
      {problem ? <Alert tone="destructive" title={problem} onDismiss={() => setProblem(null)} /> : null}
      <div className="flex flex-wrap gap-2">
        <Button size="sm" loading={busy} disabled={name.trim().length < 2} onClick={save}>
          {doing}
        </Button>
        <Button size="sm" variant="ghost" onClick={onCancel}>
          Cancel
        </Button>
      </div>
    </div>
  );
}

/**
 * The services of a project: what it builds and what it runs on, by the words that name
 * each. The platform proposes entries from what it read of the project, and nothing is on
 * the list until it is added here.
 */
export function ServicesCard({ project }: { project: string }) {
  const base = 'projects/' + encodeURIComponent(project) + '/services';
  const data = useResource<Listing>(apiUrl(base), 30000, { keepPreviousData: true });
  const [form, setForm] = useState<{ of: Service | Proposed | null } | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [reading, setReading] = useState(false);
  const [naming, setNaming] = useState<string | null>(null);
  const act = (path: string, body: Record<string, unknown> = {}) =>
    postJson(path, body)
      .then(() => data.reload())
      .catch((error: unknown) => setProblem(said(error)));
  const read = (body: Record<string, unknown> = {}) => {
    setReading(true);
    setProblem(null);
    postJson(base + '/read', body)
      .then(() => {
        setNaming(null);
        data.reload();
      })
      .catch((error: unknown) => setProblem(said(error)))
      .finally(() => setReading(false));
  };
  const listed = data.data;
  const deployment = listed?.deployment;
  const files = (deployment?.sources ?? []).reduce((sum, source) => sum + source.files, 0);
  return (
    <Card id="services" className="scroll-mt-20">
      <CardHeader>
        <CardTitle>Services of this project</CardTitle>
      </CardHeader>
      <CardBody className="grid gap-3 text-sm">
        <p className="text-muted-foreground">
          What the project builds and what it runs on. The list is read from the files that deploy the project: its Helm
          charts, and its Compose and Kustomize files, in its own repository and in one named after it for its
          deployment. It is read again every day; no model is asked. A connected project can be said to replace one of
          these, on the connection&rsquo;s page.
        </p>
        <LoadError resource={data} />
        {problem ? <Alert tone="destructive" title={problem} onDismiss={() => setProblem(null)} /> : null}
        {deployment ? (
          <div className="grid gap-2 rounded-lg border border-border p-3">
            <p className="text-foreground">
              {deployment.state === 'never'
                ? 'The repository was not read yet. It is read by itself within the hour.'
                : deployment.state === 'failed'
                  ? `The last reading did not finish: ${deployment.detail ?? 'GitHub did not answer'}`
                  : deployment.sources
                      .map(
                        (source) =>
                          `${source.repository} at ${source.commit.slice(0, 7) || 'no commit'}: ${some(source.services, 'service', 'services')} in ${some(source.files, 'file', 'files')}`,
                      )
                      .join('; ') + '.'}{' '}
              {deployment.read_at ? (
                <span className="text-muted-foreground">
                  Read <When value={deployment.read_at} />.
                </span>
              ) : null}
            </p>
            <p className="text-xs text-muted-foreground">
              {deployment.repository
                ? `Read from ${deployment.own} and from ${deployment.repository}, which you named for its deployment.`
                : `Read from ${deployment.own} and from a repository named after it for its deployment (${deployment.own}-charts, -helm, -deploy and the like), where the GitHub App can read one.`}
            </p>
            {naming !== null ? (
              <div className="flex flex-wrap items-end gap-2">
                <Field className="min-w-72">
                  <FieldLabel>The repository it is deployed from</FieldLabel>
                  <Input
                    value={naming}
                    placeholder="owner/name; empty to let the platform look"
                    onChange={(event) => setNaming(event.target.value)}
                  />
                </Field>
                <Button size="sm" loading={reading} onClick={() => read({ choose: true, repository: naming })}>
                  Save and read
                </Button>
                <Button size="sm" variant="ghost" onClick={() => setNaming(null)}>
                  Cancel
                </Button>
              </div>
            ) : (
              <div className="flex flex-wrap gap-2">
                <Button size="sm" variant="secondary" loading={reading} onClick={() => read()}>
                  Read again
                </Button>
                <Button size="sm" variant="ghost" onClick={() => setNaming(deployment.repository ?? '')}>
                  Deployed from another repository
                </Button>
              </div>
            )}
          </div>
        ) : null}
        {listed && !listed.services.length ? (
          <p className="text-foreground">
            {deployment?.state === 'read'
              ? files
                ? 'The files that deploy this project name no service. Add one yourself if it has one.'
                : 'No file that deploys this project was found: no chart, no Compose file, no Kustomize file. Name the repository it is deployed from, or add a service yourself.'
              : 'No service is on the list yet.'}
          </p>
        ) : null}
        <ul className="grid gap-2">
          {(listed?.services ?? []).map((service) => (
            <li key={service.id} className="grid gap-1 rounded-lg border border-border p-3">
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-medium text-foreground">{service.name}</span>
                <Badge tone="neutral" size="sm">
                  {KIND[service.kind]}
                </Badge>
                {service.replacement ? (
                  <Badge tone="warning" size="sm">
                    Being replaced by {service.replacement.by_project}: {service.replacement.says.toLowerCase()}
                  </Badge>
                ) : null}
                {service.gone ? (
                  <Badge tone="warning" size="sm">
                    No longer in the files that deploy it
                  </Badge>
                ) : null}
                {!service.found?.length ? (
                  <Badge tone="neutral" size="sm">
                    Added by you
                  </Badge>
                ) : null}
                <span className="flex-1" />
                <Button size="sm" variant="ghost" onClick={() => setForm({ of: service })}>
                  Change
                </Button>
                {!service.replacement ? (
                  <Button size="sm" variant="ghost" onClick={() => void act(`${base}/${service.id}/remove`)}>
                    Take off the list
                  </Button>
                ) : null}
              </div>
              {service.found?.length ? (
                <p className="text-foreground">
                  {service.found
                    .slice(0, 3)
                    .map(
                      (entry) =>
                        `${entry.how[0]?.toUpperCase() ?? ''}${entry.how.slice(1)}${entry.as !== service.name ? `, as ${entry.as}` : ''}${
                          entry.version ? ` ${entry.version}` : ''
                        }${entry.enabled === false ? ', off unless turned on' : ''} (${entry.repository}, ${entry.file})`,
                    )
                    .join('; ')}
                  {service.found.length > 3 ? `; and ${whole(service.found.length - 3)} more` : ''}.
                </p>
              ) : null}
              <p className="text-muted-foreground">
                Found in texts by: {service.aliases.join(', ')}
                {service.paths.length ? `. Lives in: ${service.paths.join(', ')}` : ''}.
              </p>
              {form?.of === service ? (
                <ServiceForm
                  start={service}
                  fixedName
                  doing="Save"
                  onCancel={() => setForm(null)}
                  onSave={(body) =>
                    postJson(`${base}/${service.id}/update`, body).then(() => {
                      setForm(null);
                      data.reload();
                    })
                  }
                />
              ) : null}
            </li>
          ))}
        </ul>
        {form && (form.of === null || !('id' in form.of)) ? (
          <ServiceForm
            start={form.of ?? { name: '', kind: 'platform', aliases: [], paths: [] }}
            fixedName={false}
            doing="Add to the list"
            onCancel={() => setForm(null)}
            onSave={(body) =>
              postJson(base, body).then(() => {
                setForm(null);
                data.reload();
              })
            }
          />
        ) : (
          <div>
            <Button size="sm" variant="secondary" onClick={() => setForm({ of: null })}>
              Add a service of your own
            </Button>
          </div>
        )}
        {listed?.proposed.length ? (
          <details>
            <summary className="cursor-pointer font-medium text-foreground">
              {some(listed.proposed.length, 'name is', 'names are')} in the documentation and the plan, and in no file
              that deploys the project
            </summary>
            <ul className="grid gap-2 pt-2">
              {listed.proposed.map((entry) => (
                <li key={entry.name} className="flex flex-wrap items-center gap-2 rounded-lg border border-border p-2">
                  <span className="font-medium text-foreground">{entry.name}</span>
                  <Badge tone="neutral" size="sm">
                    {KIND[entry.kind]}
                  </Badge>
                  <span className="text-muted-foreground">{entry.why}</span>
                  <span className="flex-1" />
                  <Button size="sm" variant="secondary" onClick={() => setForm({ of: entry })}>
                    Add
                  </Button>
                  <Button size="sm" variant="ghost" onClick={() => void act(base + '/dismiss', { name: entry.name })}>
                    Not a service of this project
                  </Button>
                </li>
              ))}
            </ul>
          </details>
        ) : null}
      </CardBody>
    </Card>
  );
}

/** The records of one group of what a replacement touches. */
function TouchedList({ project, id, group }: { project: string; id: string; group: string }) {
  const [page, setPage] = useState(1);
  const path = `projects/${encodeURIComponent(project)}/replacements/${id}/touched/${group}`;
  const data = useResource<Touched>(apiUrl(path, { page }), null, { keepPreviousData: true });
  const found = data.data;
  const [problem, setProblem] = useState<string | null>(null);
  const say = (entry: Touched['items'][number], mark: string) =>
    postJson(`projects/${encodeURIComponent(project)}/replacements/${id}/marks`, {
      kind: entry.marked_as,
      record: entry.id,
      mark,
    })
      .then(() => data.reload())
      .catch((error: unknown) => setProblem(said(error)));
  return (
    <div className="grid gap-2">
      <LoadError resource={data} />
      {problem ? <Alert tone="destructive" title={problem} onDismiss={() => setProblem(null)} /> : null}
      <ul className="grid gap-1">
        {(found?.items ?? []).map((entry) => (
          <li key={entry.id} className="grid gap-0.5 rounded-md border border-border p-2">
            <div className="flex flex-wrap items-center gap-2">
              {entry.number ? <IssueRef number={entry.number} url={entry.url} /> : null}
              {entry.kind === 'epics' || entry.kind === 'stories' ? (
                <Link href={recordUrl(found?.project ?? project, entry.kind, entry.id)}>{entry.title}</Link>
              ) : (
                <span className="text-foreground">{entry.title}</span>
              )}
              <span className="text-xs text-muted-foreground">
                named {WHERE[entry.where]}
                {entry.closed ? ' · closed' : ''}
              </span>
            </div>
            {entry.excerpt && entry.where !== 'title' ? (
              <p className="text-xs text-muted-foreground">{entry.excerpt}</p>
            ) : null}
            {entry.stands ? (
              <div className="flex flex-wrap items-center gap-2">
                <Badge tone={STANDS_TONE[entry.stands]} size="sm">
                  {entry.stands_says}
                </Badge>
                {entry.why ? <span className="text-xs text-muted-foreground">{entry.why}</span> : null}
                <span className="flex-1" />
                {entry.mark && entry.said_by === 'models' ? (
                  <span className="text-xs text-muted-foreground">Two models agreed</span>
                ) : null}
                <div className="w-72 max-w-full">
                  <SimpleSelect
                    aria-label={`What ${entry.title} is to the service`}
                    value={entry.mark ?? NOTHING}
                    items={[
                      { value: NOTHING, label: 'Nothing said' },
                      ...(found?.marks ?? []).map((mark) => ({ value: mark.mark, label: mark.says })),
                    ]}
                    onValueChange={(next) => void say(entry, !next || next === NOTHING ? '' : next)}
                  />
                </div>
              </div>
            ) : null}
          </li>
        ))}
      </ul>
      {found && found.pages > 1 ? (
        <Pagination page={found.page} pageCount={found.pages} onPageChange={setPage} />
      ) : null}
    </div>
  );
}

/** Where a replacement stands, how much it replaces and when, as a form. */
function StageForm({
  stages,
  start,
  doing,
  onSave,
  onCancel,
}: {
  stages: Stage[];
  start: {
    stage: string;
    extent: 'all' | 'part';
    capabilities: string;
    by_service: string;
    cutover_on: string;
    bug_severities?: string[];
  };
  doing: string;
  onSave: (body: Record<string, unknown>) => Promise<unknown>;
  onCancel?: () => void;
}) {
  const [stage, setStage] = useState(start.stage);
  const [extent, setExtent] = useState(start.extent);
  const [capabilities, setCapabilities] = useState(start.capabilities);
  const [byService, setByService] = useState(start.by_service);
  const [cutover, setCutover] = useState(start.cutover_on);
  const [severities, setSeverities] = useState<string[]>(start.bug_severities ?? ['critical', 'high']);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const save = () => {
    setBusy(true);
    setProblem(null);
    onSave({
      stage,
      extent,
      capabilities,
      by_service: byService,
      cutover_on: cutover || null,
      bug_severities: severities,
    })
      .catch((error: unknown) => setProblem(said(error)))
      .finally(() => setBusy(false));
  };
  return (
    <div className="grid max-w-2xl gap-3">
      <Field>
        <FieldLabel>Where it stands</FieldLabel>
        <SimpleSelect
          aria-label="Where it stands"
          value={stage}
          items={stages.map((entry) => ({ value: entry.stage, label: entry.says }))}
          onValueChange={(next) => setStage(next ?? 'planned')}
        />
        <FieldDescription>{stages.find((entry) => entry.stage === stage)?.allows}</FieldDescription>
      </Field>
      {stage === 'frozen' ? (
        <div className="grid gap-1">
          <span className="text-sm font-medium">Bugs that still go on while it is frozen</span>
          <div className="flex flex-wrap gap-2" role="group" aria-label="Severities that still go on">
            {SEVERITIES.map((key) => (
              <Button
                key={key}
                type="button"
                size="sm"
                variant={severities.includes(key) ? 'primary' : 'secondary'}
                aria-pressed={severities.includes(key)}
                onClick={() =>
                  setSeverities(severities.includes(key) ? severities.filter((k) => k !== key) : [...severities, key])
                }
              >
                {key.charAt(0).toUpperCase() + key.slice(1)}
              </Button>
            ))}
          </div>
        </div>
      ) : null}
      <Field>
        <FieldLabel>How much is replaced</FieldLabel>
        <SimpleSelect
          aria-label="How much is replaced"
          value={extent}
          items={[
            { value: 'all', label: 'All of the service' },
            { value: 'part', label: 'The capabilities I name' },
          ]}
          onValueChange={(next) => setExtent(next === 'part' ? 'part' : 'all')}
        />
      </Field>
      {extent === 'part' ? (
        <Field>
          <FieldLabel htmlFor="replacement-capabilities">Which capabilities</FieldLabel>
          <Textarea
            id="replacement-capabilities"
            autosize
            minRows={2}
            maxLength={4000}
            value={capabilities}
            onValueChange={setCapabilities}
          />
        </Field>
      ) : null}
      <Field className="max-w-sm">
        <FieldLabel htmlFor="replacement-by">By which service of the connected project (optional)</FieldLabel>
        <Input id="replacement-by" value={byService} onValueChange={setByService} maxLength={80} />
      </Field>
      <Field className="max-w-xs">
        <FieldLabel htmlFor="replacement-date">Day of the cut-over (optional)</FieldLabel>
        <Input id="replacement-date" type="date" value={cutover} onValueChange={setCutover} />
      </Field>
      {problem ? <Alert tone="destructive" title={problem} onDismiss={() => setProblem(null)} /> : null}
      <div className="flex flex-wrap gap-2">
        <Button size="sm" loading={busy} onClick={save}>
          {doing}
        </Button>
        {onCancel ? (
          <Button size="sm" variant="ghost" onClick={onCancel}>
            Cancel
          </Button>
        ) : null}
      </div>
    </div>
  );
}

/**
 * What a connection replaces: the services of one project that the other is said to
 * replace, each with what that touches, counted by what is stated. And the form to say it.
 */
export function Replacements({ project, connection }: { project: string; connection: string }) {
  const path = `projects/${encodeURIComponent(project)}/connections/${connection}/replacements`;
  const data = useResource<OfConnection>(apiUrl(path), 30000, { keepPreviousData: true });
  const [saying, setSaying] = useState<string | null>(null);
  const [changing, setChanging] = useState<string | null>(null);
  const [open, setOpen] = useState<string | null>(null);
  const [withdrawing, setWithdrawing] = useState<Replacement | null>(null);
  const found = data.data;
  if (!found) return <LoadError resource={data} />;
  const own = (id: string) => `projects/${encodeURIComponent(project)}/replacements/${id}`;
  return (
    <Card id="replaces" className="scroll-mt-20">
      <CardHeader>
        <CardTitle>Services this connection replaces</CardTitle>
      </CardHeader>
      <CardBody className="grid gap-3 text-sm">
        <p className="text-muted-foreground">
          Say here that the connected project takes the place of a service. What that touches is counted at once, by
          what is stated: the records, the documentation and the files that name the service. No model is asked, and
          saying it changes no record.
        </p>
        <LoadError resource={data} />
        {!found.replacements.length ? <p className="text-foreground">Nothing is said to be replaced.</p> : null}
        {found.replacements.map((row) => (
          <div key={row.id} className="grid gap-2 rounded-lg border border-border p-3">
            <div className="flex flex-wrap items-center gap-2">
              <span className="font-medium text-foreground">
                {row.by_project}
                {row.by_service ? ` (${row.by_service})` : ''} replaces {row.service.name} of {row.in_project}
              </span>
              <Badge tone="warning" size="sm">
                {row.says}
              </Badge>
              <span className="text-muted-foreground">
                {row.extent === 'all' ? 'All of it' : `Part of it: ${row.capabilities}`}
                {row.cutover_on ? ` · cut-over on ${row.cutover_on}` : ''}
              </span>
            </div>
            <p className="text-foreground">{row.allows}</p>
            <p className="text-xs text-muted-foreground">
              A record counts as work on the old service when its title names the service, or when you say so below. One
              that names it only in its text is nobody&rsquo;s until you say, and one an approved link ties to the
              replacing project is the migration. A held Issue is not started by a queue, a trigger or a flow, and no
              run writes new records for what is held.
            </p>
            <ul className="grid gap-1">
              {row.touches
                .filter((group) => group.count)
                .map((group) => (
                  <li key={group.group} className="grid gap-1">
                    <div className="flex flex-wrap items-baseline gap-2">
                      <Button
                        size="sm"
                        variant="ghost"
                        aria-expanded={open === row.id + group.group}
                        onClick={() => setOpen(open === row.id + group.group ? null : row.id + group.group)}
                      >
                        {whole(group.count)}
                      </Button>
                      <span className="text-foreground">{group.label}</span>
                      <span className="text-xs text-muted-foreground">
                        {group.in_title ? `${whole(group.in_title)} in the title. ` : ''}
                        {group.expected}
                      </span>
                    </div>
                    {open === row.id + group.group ? (
                      <TouchedList project={project} id={row.id} group={group.group} />
                    ) : null}
                  </li>
                ))}
            </ul>
            {!row.touches.some((group) => group.count) ? (
              <p className="text-foreground">No record, document or file names it.</p>
            ) : null}
            {row.in_project === project ? <Sorting project={project} id={row.id} /> : null}
            {row.in_project === project ? <Carrying project={project} id={row.id} /> : null}
            {row.in_project === project ? <MigrationPlan project={project} id={row.id} /> : null}
            {row.in_project === project ? (
              <Retiring project={project} id={row.id} onChanged={() => data.reload()} />
            ) : null}
            {changing === row.id ? (
              <StageForm
                stages={found.stages}
                start={{
                  stage: row.stage,
                  extent: row.extent,
                  capabilities: row.capabilities,
                  by_service: row.by_service ?? '',
                  cutover_on: row.cutover_on ?? '',
                  bug_severities: row.bug_severities,
                }}
                doing="Save"
                onCancel={() => setChanging(null)}
                onSave={(body) =>
                  postJson(own(row.id) + '/update', body).then(() => {
                    setChanging(null);
                    data.reload();
                  })
                }
              />
            ) : (
              <div className="flex flex-wrap gap-2">
                <Button size="sm" variant="secondary" onClick={() => setChanging(row.id)}>
                  Change the stage
                </Button>
                <Button size="sm" variant="ghost" onClick={() => setWithdrawing(row)}>
                  Withdraw
                </Button>
              </div>
            )}
          </div>
        ))}
        {found.services.length ? (
          <div className="grid gap-2">
            <Field className="max-w-md">
              <FieldLabel>Say that a service is replaced</FieldLabel>
              <SimpleSelect
                aria-label="The service that is replaced"
                value={saying}
                placeholder="Choose a service"
                items={found.services.map((service) => ({
                  value: service.id,
                  label: `${service.name} of ${service.project}, by ${service.by_project}`,
                }))}
                onValueChange={(next) => setSaying(next ?? null)}
              />
            </Field>
            {saying ? (
              <StageForm
                key={saying}
                stages={found.stages}
                start={{ stage: 'planned', extent: 'all', capabilities: '', by_service: '', cutover_on: '' }}
                doing="Say it"
                onCancel={() => setSaying(null)}
                onSave={(body) =>
                  postJson(path, { ...body, service: saying }).then(() => {
                    setSaying(null);
                    data.reload();
                  })
                }
              />
            ) : null}
          </div>
        ) : !found.replacements.length ? (
          <p className="text-muted-foreground">
            Neither project has a service on its list. Add one under &ldquo;Services of this project&rdquo;, on the
            Connections page of the project that has it.
          </p>
        ) : null}
        {withdrawing ? (
          <Confirm
            title={`Withdraw the replacement of ${withdrawing.service.name}?`}
            about="The statement is taken back and kept as the record that it was said. No record is changed by it."
            action="Withdraw"
            run={() => postJson(own(withdrawing.id) + '/withdraw')}
            onClose={() => setWithdrawing(null)}
            onDone={() => data.reload()}
          />
        ) : null}
      </CardBody>
    </Card>
  );
}
