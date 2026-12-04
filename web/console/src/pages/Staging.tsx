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
  PasswordInput,
  Switch,
} from '@gntik-ai/ui';
import { useEffect, useState } from 'react';
import { apiUrl, postJson, useResource } from '../api';
import { Confirm } from '../confirm';
import { LoadError, When } from '../parts';
import { useSubmit } from './ProjectDialogs';

interface Installed {
  application: string;
  namespace: string;
  sources: { repository: string; path: string; target: string }[];
  revision: string | null;
  sync: string;
  health: string;
  synced_at: string | null;
  automated: boolean;
  images: string[];
  own: string[];
  version: string | null;
  tags: string[];
  commit: string | null;
  urls: string[];
  hosts: string[];
}
interface Shown {
  connection: {
    server: string;
    username: string;
    state: 'ok' | 'failed';
    detail: string | null;
    checked_at: string | null;
  } | null;
  /** Whether this installation can seal a password at all. */
  can_seal: boolean;
  environment: {
    name: string;
    application: string;
    state: 'never' | 'read' | 'failed';
    detail: string | null;
    read_at: string | null;
    installed: Installed | null;
    /** Whether the platform may ask Argo CD to synchronize it. */
    syncs: boolean;
  } | null;
  application: { url: string | null; hosts: string[]; identity: boolean };
  /** Hosts Argo CD says the application answers on that a sandbox may not reach yet. */
  unreached: string[];
}

const plural = (count: number, one: string, many: string) => `${count} ${count === 1 ? one : many}`;

/** The sign-in the platform reads Argo CD with: one for every project. */
function Connect({ onDone }: { onDone: () => void }) {
  const [server, setServer] = useState('');
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const connect = useSubmit(() => postJson('argo', { server, username, password }), onDone);
  return (
    <div className="grid gap-3 rounded-lg border border-border p-3">
      <p className="text-foreground">The platform has no sign-in to Argo CD yet.</p>
      <p className="text-[13px] text-muted-foreground">
        One sign-in serves every project. It is tried before it is kept, the password is sealed in the database with
        the platform’s key and never shown again, and it is used only to read the applications projects name.
      </p>
      {connect.problem ? <Alert tone="destructive" title={connect.problem} /> : null}
      <Field>
        <FieldLabel>Address of Argo CD</FieldLabel>
        <Input
          maxLength={300}
          placeholder="https://argocd.example.com"
          value={server}
          onValueChange={setServer}
          inputClassName="font-mono"
        />
      </Field>
      <div className="grid gap-3 sm:grid-cols-2">
        <Field>
          <FieldLabel>User</FieldLabel>
          <Input maxLength={120} autoComplete="off" value={username} onValueChange={setUsername} />
        </Field>
        <Field>
          <FieldLabel>Password</FieldLabel>
          <PasswordInput maxLength={300} autoComplete="new-password" value={password} onValueChange={setPassword} />
        </Field>
      </div>
      <div>
        <Button
          loading={connect.pending}
          disabled={!server.trim() || !username.trim() || !password}
          onClick={() => void connect.submit()}
        >
          Connect Argo CD
        </Button>
      </div>
    </div>
  );
}

/** What is installed, as it was read last. */
function InstalledNow({ installed }: { installed: Installed }) {
  const source = installed.sources[0];
  return (
    <div className="grid gap-2 rounded-lg border border-border p-3">
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-muted-foreground">Installed:</span>
        <span className="font-mono font-medium text-foreground">
          {installed.version ?? (installed.tags.length ? installed.tags.join(', ') : 'no image of the project’s own')}
        </span>
        <Badge tone={installed.sync === 'Synced' ? 'success' : 'warning'} size="sm">
          {installed.sync}
        </Badge>
        <Badge tone={installed.health === 'Healthy' ? 'success' : 'warning'} size="sm">
          {installed.health}
        </Badge>
      </div>
      {installed.commit ? (
        <p className="text-[13px]">
          The tag names commit <span className="font-mono">{installed.commit}</span> of the project’s repository.
        </p>
      ) : installed.tags.length > 1 ? (
        <p className="text-[13px]">The project’s own images carry different tags, so no one version is installed.</p>
      ) : null}
      <p className="text-[13px] text-muted-foreground">
        Deployed{source ? ` from ${source.repository}${source.path ? ', ' + source.path : ''}` : ''}
        {installed.revision ? (
          <>
            {' '}
            at <span className="font-mono">{installed.revision.slice(0, 8)}</span>
          </>
        ) : null}
        {installed.namespace ? ` into ${installed.namespace}` : ''}
        {installed.synced_at ? (
          <>
            , synchronized <When value={installed.synced_at} />
          </>
        ) : null}
        . {installed.automated ? 'Argo CD synchronizes it by itself.' : 'Argo CD synchronizes it when it is told to.'}
      </p>
      <details className="text-[13px]">
        <summary>
          {plural(installed.own.length, 'image of the project’s own', 'images of the project’s own')}, of{' '}
          {installed.images.length} that run
        </summary>
        <ul className="mt-2 grid gap-1 font-mono text-[12px]">
          {installed.images.map((image) => (
            <li key={image} className={installed.own.includes(image) ? 'text-foreground' : 'text-muted-foreground'}>
              {image}
            </li>
          ))}
        </ul>
      </details>
    </div>
  );
}

/**
 * A project's staging: the application of Argo CD that deploys it is named, and what is
 * installed there is read from Argo CD. Reading changes nothing.
 */
export function StagingCard({ project, onChanged }: { project: string; onChanged: () => void }) {
  const base = 'projects/' + encodeURIComponent(project) + '/staging';
  const shown = useResource<Shown>(apiUrl(base), 60_000, { keepPreviousData: true });
  const data = shown.data;
  const [name, setName] = useState('');
  const [forgetting, setForgetting] = useState(false);
  const kept = data?.environment?.application ?? '';
  useEffect(() => setName(kept), [kept]);
  const reload = () => {
    shown.reload();
    onChanged();
  };
  const save = useSubmit(() => postJson(base, { application: name.trim() }), reload);
  const read = useSubmit(() => postJson(base + '/read'), reload);
  const allowed = data?.environment?.syncs ?? false;
  const [syncs, setSyncs] = useState(false);
  const [password, setPassword] = useState('');
  useEffect(() => setSyncs(allowed), [allowed]);
  const allow = useSubmit(
    () => postJson(base + '/syncs', { allowed: syncs, current_password: password }),
    () => {
      setPassword('');
      reload();
    },
  );
  // The address a browser opens: the one that is set, or the host with the shortest name.
  const main =
    data?.application.url ??
    (data?.unreached.length
      ? `https://${[...data.unreached].sort((a, b) => a.length - b.length || a.localeCompare(b))[0]}/`
      : '');
  const reach = useSubmit(
    () =>
      postJson(`projects/${encodeURIComponent(project)}/application`, {
        url: main,
        hosts: [...(data?.application.hosts ?? []), ...(data?.unreached ?? [])].filter(
          (host) => host !== new URL(main).hostname,
        ),
        username: '',
        password: '',
      }),
    reload,
  );
  if (!data) return <LoadError resource={shown} />;
  const { connection, environment } = data;
  return (
    <Card id="staging" className="scroll-mt-20">
      <CardHeader>
        <CardTitle>Staging</CardTitle>
        <div className="ml-auto flex items-center gap-2">
          {environment?.installed ? (
            <Badge tone="success" size="sm">
              {environment.installed.version ?? 'Read'}
            </Badge>
          ) : (
            <Badge tone="neutral" size="sm">
              Not named
            </Badge>
          )}
        </div>
      </CardHeader>
      <CardBody className="grid gap-4 text-sm">
        <p className="text-[13px] text-muted-foreground">
          Where the project is installed for trying it: the application of Argo CD that deploys it. You name the
          application; the revision the cluster is synchronized to, the images that run and the version of the
          project’s own are read from Argo CD, not typed. Reading changes nothing there. A bug is shown against what
          is installed here before it is fixed.
        </p>
        <LoadError resource={shown} />
        {!data.can_seal ? (
          <Alert tone="warning" title="This installation has no key to seal a password with, so Argo CD cannot be connected." />
        ) : !connection ? (
          <Connect onDone={reload} />
        ) : (
          <p className="text-[13px]">
            <span className="text-muted-foreground">Argo CD: </span>
            <span className="font-mono text-foreground">{connection.server}</span> as{' '}
            <span className="text-foreground">{connection.username}</span>{' '}
            <Badge tone={connection.state === 'ok' ? 'success' : 'warning'} size="sm">
              {connection.state === 'ok' ? 'Signed in' : 'The last reading failed'}
            </Badge>{' '}
            <button type="button" className="underline" onClick={() => setForgetting(true)}>
              Forget the sign-in
            </button>
          </p>
        )}
        {save.problem || read.problem || reach.problem ? (
          <Alert tone="destructive" title={save.problem ?? read.problem ?? reach.problem ?? ''} />
        ) : null}
        <Field>
          <FieldLabel>Application of Argo CD</FieldLabel>
          <Input
            maxLength={120}
            placeholder="my-project-staging"
            value={name}
            onValueChange={setName}
            inputClassName="font-mono"
          />
          <FieldDescription>Its name in Argo CD. Empty for a project that has no staging.</FieldDescription>
        </Field>
        <div className="flex flex-wrap items-center gap-2">
          <Button loading={save.pending} disabled={name.trim() === kept} onClick={() => void save.submit()}>
            {name.trim() ? 'Save and read' : 'Take the staging away'}
          </Button>
          {environment ? (
            <Button variant="secondary" loading={read.pending} disabled={!connection} onClick={() => void read.submit()}>
              Read again
            </Button>
          ) : null}
          {environment?.read_at ? (
            <span className="text-[12px] text-muted-foreground">
              Read <When value={environment.read_at} />
            </span>
          ) : null}
        </div>
        {environment?.state === 'failed' && environment.detail ? (
          <Alert
            tone="warning"
            title={environment.detail}
            description={environment.installed ? 'What is shown below is what was read before.' : undefined}
          />
        ) : null}
        {environment?.installed ? <InstalledNow installed={environment.installed} /> : null}
        {environment?.installed && data.unreached.length ? (
          <div className="grid gap-2 rounded-lg border border-border p-3">
            <p className="text-[13px]">
              Argo CD says the application answers on {plural(data.unreached.length, 'host', 'hosts')} a sandbox may not
              reach yet: <span className="font-mono text-foreground">{data.unreached.join(', ')}</span>. A step that
              looks at staging reaches only the application’s address and the hosts named with it, in the card
              Application.
            </p>
            <div>
              <Button variant="secondary" loading={reach.pending} onClick={() => void reach.submit()}>
                {data.application.url
                  ? 'Add them to the application’s hosts'
                  : `Set the application to ${main} with these hosts`}
              </Button>
            </div>
          </div>
        ) : null}
        {environment?.installed && !data.application.identity ? (
          <p className="text-[13px] text-muted-foreground">
            No test identity is stored for the application: a step that has to sign in to staging cannot. Store one in
            the card Application.
          </p>
        ) : null}
        {environment ? (
          <div className="grid gap-3 border-t border-border pt-4">
            <p className="text-sm font-medium">When a run has merged a change</p>
            <p className="text-[13px] text-muted-foreground">
              A run that fixes a bug or delivers an issue follows its merge until it runs here: the image built from
              it, its tag written to what deploys staging, the application synchronized and healthy. For a bug, the
              script that showed it on staging is then run against it again. The platform builds nothing and writes no
              tag: that is the project’s own pipeline.
            </p>
            {allow.problem ? <Alert tone="destructive" title={allow.problem} /> : null}
            <Switch
              label="The platform may ask Argo CD to synchronize it"
              checked={syncs}
              onCheckedChange={setSyncs}
            />
            <p className="-mt-2 text-[12px] text-muted-foreground">
              Off: the run waits until somebody synchronizes it, and says so. On: once what the application would
              install holds the merge, the platform asks Argo CD to synchronize it, once. It prunes nothing, forces
              nothing and rolls nothing back; an application that does not come up healthy is said, and left to you.
            </p>
            {syncs !== allowed ? (
              <div className="flex flex-wrap items-end gap-2">
                <Field className="w-full max-w-sm">
                  <FieldLabel>Your password, to confirm</FieldLabel>
                  <PasswordInput
                    name="current_password"
                    autoComplete="current-password"
                    maxLength={128}
                    value={password}
                    onValueChange={setPassword}
                  />
                </Field>
                <Button loading={allow.pending} disabled={!password} onClick={() => void allow.submit()}>
                  Save
                </Button>
              </div>
            ) : null}
          </div>
        ) : null}
        {forgetting ? (
          <Confirm
            title="Forget the sign-in to Argo CD?"
            about="The platform can read no project’s staging until Argo CD is connected again. What was read stays as it was read."
            action="Forget it"
            run={() => postJson('argo/forget')}
            onClose={() => setForgetting(false)}
            onDone={reload}
          />
        ) : null}
      </CardBody>
    </Card>
  );
}
