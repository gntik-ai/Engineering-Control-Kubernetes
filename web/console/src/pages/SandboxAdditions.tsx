import { Alert, Badge, Button, Card, CardBody, CardHeader, CardTitle } from '@gntik-ai/ui';
import { useState } from 'react';
import { apiUrl, postJson, useResource, type SandboxAdditions } from '../api';
import { Confirm } from '../confirm';
import { LoadError } from '../parts';

/** What the project's runs are given beyond the sandbox image: a toolchain its commands start,
 * a browser its tests drive, a database beside the step, what the supervisor installed with
 * commands of its own. A run that shows such a lack is given it, and the project keeps it for
 * its next runs; here it is seen, taken away, or added by name. */
export function SandboxAdditionsCard({ project }: { project: string }) {
  const path = `projects/${encodeURIComponent(project)}/sandbox-additions`;
  const additions = useResource<SandboxAdditions>(apiUrl(path));
  const kept = additions.data?.kept ?? [];
  const [pending, setPending] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  // The namespace that is about to be given ('' for none any more), while it is confirmed.
  const [giving, setGiving] = useState<string | null>(null);
  const namespace = additions.data?.namespace;
  const set = async (key: string, keep: boolean) => {
    setPending(true);
    setProblem(null);
    try {
      await postJson(path, { key, kept: keep });
      additions.reload();
    } catch (error) {
      setProblem(error instanceof Error ? error.message : 'The request failed.');
    } finally {
      setPending(false);
    }
  };
  return (
    <Card id="sandbox-additions">
      <CardHeader>
        <CardTitle>What its runs are given</CardTitle>
        <div className="ml-auto flex items-center gap-2">
          {additions.data ? (
            <Badge tone="neutral" size="sm">
              {kept.length ? `${kept.length} beyond the image` : 'The image alone'}
            </Badge>
          ) : null}
        </div>
      </CardHeader>
      <CardBody className="grid gap-3">
        <p className="text-[13px] text-muted-foreground">
          A run starts with the sandbox image and what the project&rsquo;s installation puts there. A toolchain the
          project&rsquo;s own commands start and the image does not hold (Rust) is added before the installation. When
          a step shows that it lacks something else the platform knows how to add, the run is given it and goes on; what
          the platform does not know, the supervisor installs with commands of its own. The project keeps all of it: its
          next runs are given the same before a step has to find it missing. The image is not changed. Taking an entry
          away holds from the next run on; a run that shows the lack again is given it again.
        </p>
        <LoadError resource={additions} />
        {problem ? <Alert tone="destructive" title={problem} /> : null}
        {kept.length ? (
          <ul className="grid gap-2">
            {kept.map((entry) => (
              <li key={entry.key} className="flex flex-wrap items-baseline gap-2 rounded-md border border-border p-2 text-[13px]">
                <span className="font-medium">{entry.title}</span>
                <span className="text-muted-foreground">{entry.adds}</span>
                <span className="basis-full text-[12px] text-muted-foreground">
                  {entry.since ? `Since ${new Date(entry.since).toLocaleString()}` : 'Kept'}
                  {entry.by ? `, by the ${entry.by}` : ''}
                  {entry.why ? `: ${entry.why}` : ''}
                </span>
                <Button
                  size="sm"
                  variant="secondary"
                  disabled={pending}
                  onClick={() => void set(entry.key, false)}
                >
                  Take it away
                </Button>
              </li>
            ))}
          </ul>
        ) : additions.data ? (
          <p className="text-[13px]">No run of this project has needed more than the image so far.</p>
        ) : null}
        {namespace && (namespace.name || namespace.offered.length) ? (
          <div id="cluster-namespace" className="grid gap-2 rounded-md border border-border p-2 text-[13px]">
            <div className="flex flex-wrap items-baseline gap-2">
              <span className="font-medium">A namespace of the cluster</span>
              {namespace.name ? (
                <Badge tone={namespace.in_force ? 'success' : 'warning'} size="sm">
                  {namespace.in_force ? namespace.name : `${namespace.name}, no longer offered`}
                </Badge>
              ) : (
                <Badge tone="neutral" size="sm">None</Badge>
              )}
            </div>
            <p className="text-muted-foreground">
              {namespace.name
                ? `The sandboxes of its runs are signed in to the cluster as an account that may act in ${namespace.name} and in no other namespace. Tests that need a cluster run there, beside whatever else is installed in it.`
                : 'Its sandboxes have no sign-in to the cluster and reach nothing of it. Given a namespace, they are an account that may act in that namespace and in no other, so that tests which need a cluster can run.'}{' '}
              No run is given this by itself. It holds from the next step that starts.
            </p>
            <div className="flex flex-wrap gap-2">
              {namespace.offered
                .filter((name) => name !== namespace.name)
                .map((name) => (
                  <Button key={name} size="sm" variant="secondary" disabled={pending} onClick={() => setGiving(name)}>
                    Work in {name}
                  </Button>
                ))}
              {namespace.name ? (
                <Button size="sm" variant="secondary" disabled={pending} onClick={() => setGiving('')}>
                  Take it away
                </Button>
              ) : null}
            </div>
          </div>
        ) : null}
        {giving !== null ? (
          <Confirm
            title={giving ? `Let its sandboxes work in ${giving}?` : 'Take the namespace away?'}
            about={
              giving
                ? `Every step of this project's runs that works on its code, an agent's included, may then create, change and delete what is in ${giving}, and read its Secrets. Its agents are told to touch only what their run created. The project's runs are given kubectl as well.`
                : 'From the next step on its sandboxes have no sign-in to the cluster. Tests that need one say so again.'
            }
            action={giving ? 'Let them work there' : 'Take it away'}
            password
            run={(password) =>
              postJson(`projects/${encodeURIComponent(project)}/cluster-namespace`, {
                namespace: giving || null,
                current_password: password,
              })
            }
            onClose={() => setGiving(null)}
            onDone={() => additions.reload()}
          />
        ) : null}
        {additions.data?.can_add.length ? (
          <div className="grid gap-1">
            <p className="text-[12px] text-muted-foreground">Give its next runs, without waiting for a step to miss it:</p>
            <div className="flex flex-wrap gap-2">
              {additions.data.can_add.map((entry) => (
                <Button
                  key={entry.key}
                  size="sm"
                  variant="secondary"
                  title={entry.adds}
                  disabled={pending}
                  onClick={() => void set(entry.key, true)}
                >
                  {entry.title}
                </Button>
              ))}
            </div>
          </div>
        ) : null}
      </CardBody>
    </Card>
  );
}
