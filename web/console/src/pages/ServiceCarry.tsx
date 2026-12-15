import { Alert, Badge, Button, Link } from '@gntik-ai/ui';
import { useEffect, useState } from 'react';
import { ApiError, apiUrl, postJson, useResource } from '../api';
import { Confirm } from '../confirm';
import { IssueRef, LoadError, When } from '../parts';
import { recordUrl } from '../router';
import { type Model, type Run, dollars, isAsking, some, whole } from './ChoiceRun';

interface Line {
  id: string;
  kind: string;
  called: string;
  number: number | null;
  url: string | null;
  title: string;
  reason: string | null;
  /** Why it cannot be closed yet, where that is so. */
  blocked?: string | null;
  under?: { id: string; kind: string; title: string }[];
  label?: string;
}
interface Proposal extends Line {
  stale: boolean;
  before: { title: string; text: string };
  after: { title: string; text: string };
  /** Where the model thinks the work is done. */
  belongs: 'here' | 'there';
  can_move: boolean;
  model: string | null;
}
interface Batch {
  id: string;
  kind: string;
  says: string;
  state: 'applied' | 'undone';
  decided_at: string;
  undone_at: string | null;
  states: Record<string, number>;
  lines: { id: string; title: string; action: string; state: string; detail: string | null }[];
}
interface Carried {
  service: string;
  by: string;
  stage: string;
  can: boolean;
  why_not: string | null;
  close: { lines: Line[]; digest: string };
  labels: { lines: Line[]; digest: string; names: { old: string; new: string } };
  rewrites: {
    marked: number;
    to_ask: number;
    model: Model | null;
    can_start: boolean;
    why_not: string | null;
    run: Run | null;
    proposals: Proposal[];
    digest: string;
    failed: { id: string; title: string; detail: string }[];
  };
  batches: Batch[];
}

const said = (error: unknown) =>
  error instanceof ApiError ? error.message : 'The change could not be made. Try again.';
const DONE: Record<string, string> = {
  applied: 'done',
  skipped: 'left as it was',
  undone: 'taken back',
  kept: 'could not be taken back',
  pending: 'not finished',
};
const DID: Record<string, string> = {
  close: 'Closed',
  label: 'Labelled',
  reword: 'Rewritten',
  move: 'Proposed in the replacing project and closed here',
};

function Named({ project, row }: { project: string; row: { kind: string; id: string; title: string } }) {
  return row.kind === 'epics' || row.kind === 'stories' ? (
    <Link href={recordUrl(project, row.kind, row.id)}>{row.title}</Link>
  ) : (
    <span className="text-foreground">{row.title}</span>
  );
}

function Row({ project, line, children }: { project: string; line: Line; children?: React.ReactNode }) {
  return (
    <li className="grid gap-0.5 rounded-md border border-border p-2">
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-xs text-muted-foreground">{line.called}</span>
        {line.number ? <IssueRef number={line.number} url={line.url} /> : null}
        <Named project={project} row={line} />
        {line.label ? (
          <Badge tone="info" size="sm">
            {line.label}
          </Badge>
        ) : null}
        <span className="flex-1" />
        {children}
      </div>
      {line.blocked ? <p className="text-xs text-muted-foreground">Left as it is: {line.blocked}</p> : null}
      {line.blocked && line.under?.length ? (
        <ul className="ms-4 list-disc text-xs text-muted-foreground">
          {line.under.map((entry) => (
            <li key={entry.id}>
              {entry.kind === 'stories' ? 'User Story' : entry.kind === 'epics' ? 'Epic' : 'Issue'}: {entry.title}
            </li>
          ))}
        </ul>
      ) : null}
    </li>
  );
}

/** One proposal of a rewrite, before and after, and where it is to be done. */
function Rewrite({
  project,
  by,
  row,
  out,
  there,
  onOut,
  onThere,
  onAside,
}: {
  project: string;
  by: string;
  row: Proposal;
  out: boolean;
  there: boolean;
  onOut: () => void;
  onThere: () => void;
  onAside: () => void;
}) {
  return (
    <li className="grid gap-2 rounded-lg border border-border p-3">
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-xs text-muted-foreground">{row.called}</span>
        {row.number ? <IssueRef number={row.number} url={row.url} /> : null}
        <Named project={project} row={row} />
        {row.stale ? (
          <Badge tone="warning" size="sm">
            The record changed since: the next run writes it again
          </Badge>
        ) : null}
        <span className="text-xs text-muted-foreground">written by {row.model ?? 'a model'}</span>
      </div>
      <div className="grid gap-2 md:grid-cols-2">
        <div className="grid content-start gap-1 rounded-md border border-border p-2">
          <span className="text-xs text-muted-foreground">As it is</span>
          <span className="font-medium text-foreground">{row.before.title}</span>
          <p className="whitespace-pre-wrap text-xs text-muted-foreground">{row.before.text}</p>
        </div>
        <div className="grid content-start gap-1 rounded-md border border-border p-2">
          <span className="text-xs text-muted-foreground">For the capability</span>
          <span className="font-medium text-foreground">{row.after.title}</span>
          <p className="whitespace-pre-wrap text-xs text-foreground">{row.after.text}</p>
        </div>
      </div>
      {row.reason ? <p className="text-xs text-muted-foreground">{row.reason}</p> : null}
      <div className="flex flex-wrap items-center gap-2">
        <Button size="sm" variant={out ? 'primary' : 'ghost'} aria-pressed={out} onClick={onOut}>
          Leave out
        </Button>
        {row.can_move ? (
          <Button size="sm" variant={there ? 'primary' : 'ghost'} aria-pressed={there} onClick={onThere}>
            Propose it in {by} and close it here
          </Button>
        ) : null}
        <Button size="sm" variant="ghost" onClick={onAside}>
          Set aside
        </Button>
        {row.belongs === 'there' && row.can_move ? (
          <span className="text-xs text-muted-foreground">The model thinks {by} has to do this work.</span>
        ) : null}
      </div>
    </li>
  );
}

/**
 * Carrying a replacement out: what would be closed, labelled and rewritten from what each
 * record was said to be, approved batch by batch, and what was done, to take it back.
 */
export function Carrying({ project, id }: { project: string; id: string }) {
  const root = `projects/${encodeURIComponent(project)}/replacements`;
  const base = `${root}/${id}`;
  const [fast, setFast] = useState(false);
  const carried = useResource<Carried>(apiUrl(base + '/carrying'), fast ? 4000 : 30000, {
    keepPreviousData: true,
  });
  const [out, setOut] = useState<string[]>([]);
  const [there, setThere] = useState<string[]>([]);
  const [approving, setApproving] = useState<'close' | 'labels' | 'reword' | null>(null);
  const [undoing, setUndoing] = useState<Batch | null>(null);
  const [writing, setWriting] = useState(false);
  const [open, setOpen] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const data = carried.data;
  useEffect(() => setFast(isAsking(data?.rewrites.run ?? null)), [data]);
  if (!data) return <LoadError resource={carried} />;
  const flip = (list: string[], set: (next: string[]) => void, key: string) =>
    set(list.includes(key) ? list.filter((entry) => entry !== key) : [...list, key]);
  const act = (key: string, path: string, body?: Record<string, unknown>) => {
    setBusy(key);
    setProblem(null);
    postJson(path, body)
      .then(() => carried.reload())
      .catch((error: unknown) => setProblem(said(error)))
      .finally(() => setBusy(null));
  };
  const { close, labels, rewrites } = data;
  const run = rewrites.run;
  const live = run ? ['queued', 'running', 'paused', 'held'].includes(run.state) : false;
  const closing = close.lines.filter((line) => !line.blocked && !out.includes(line.id));
  const labelling = labels.lines.filter((line) => !out.includes(line.id));
  const rewriting = rewrites.proposals.filter((row) => !row.stale && !out.includes(row.id));
  const moving = rewriting.filter((row) => there.includes(row.id) && row.can_move);
  const skipped = (lines: Line[], also: Line[] = []) => [
    ...lines.filter((line) => out.includes(line.id)).map((line) => line.id),
    ...also.map((line) => line.id),
  ];
  const nothing = !close.lines.length && !labels.lines.length && !rewrites.marked && !data.batches.length;
  return (
    <div className="grid gap-2 rounded-lg border border-border p-3">
      <h3 className="font-medium text-foreground">Carrying it out</h3>
      <p className="text-xs text-muted-foreground">
        From what each record was said to be follows what is done with it. You approve the lines you see, and each batch
        can be taken back. An Issue is closed on GitHub as not planned, with a comment that names {data.by}; an Epic or
        a User Story is closed here. A record with open work under it that is not itself work on {data.service} is left.
      </p>
      <LoadError resource={carried} />
      {data.why_not ? <Alert tone="info" title={data.why_not} /> : null}
      {problem ? <Alert tone="destructive" title={problem} onDismiss={() => setProblem(null)} /> : null}
      {nothing ? (
        <p className="text-foreground">
          Nothing to carry out yet: no record is said to be work on {data.service}, or worded by it.
        </p>
      ) : null}

      {close.lines.length ? (
        <div className="grid gap-1">
          <div className="flex flex-wrap items-center gap-2">
            <h4 className="font-medium text-foreground">
              {some(close.lines.length, 'record is', 'records are')} work on {data.service} and still open
            </h4>
            <Button size="sm" disabled={!data.can || !closing.length} onClick={() => setApproving('close')}>
              Close {closing.length === 1 ? 'it' : `these ${whole(closing.length)}`}
            </Button>
          </div>
          <ul className="grid gap-1">
            {close.lines.map((line) => (
              <Row key={line.id} project={project} line={line}>
                {line.blocked ? null : (
                  <Button
                    size="sm"
                    variant={out.includes(line.id) ? 'primary' : 'ghost'}
                    aria-pressed={out.includes(line.id)}
                    onClick={() => flip(out, setOut, line.id)}
                  >
                    Leave out
                  </Button>
                )}
              </Row>
            ))}
          </ul>
        </div>
      ) : null}

      {labels.lines.length ? (
        <div className="grid gap-1">
          <div className="flex flex-wrap items-center gap-2">
            <h4 className="font-medium text-foreground">
              {some(labels.lines.length, 'issue lacks its label', 'issues lack their label')} on GitHub
            </h4>
            <Button
              size="sm"
              variant="secondary"
              disabled={!data.can || !labelling.length}
              onClick={() => setApproving('labels')}
            >
              Label {labelling.length === 1 ? 'it' : `these ${whole(labelling.length)}`}
            </Button>
            <span className="text-xs text-muted-foreground">
              &ldquo;{labels.names.old}&rdquo; on what is held for the old service, &ldquo;{labels.names.new}&rdquo; on
              the migration.
            </span>
          </div>
          <ul className="grid gap-1">
            {labels.lines.map((line) => (
              <Row key={line.id + (line.label ?? '')} project={project} line={line}>
                <Button
                  size="sm"
                  variant={out.includes(line.id) ? 'primary' : 'ghost'}
                  aria-pressed={out.includes(line.id)}
                  onClick={() => flip(out, setOut, line.id)}
                >
                  Leave out
                </Button>
              </Row>
            ))}
          </ul>
        </div>
      ) : null}

      {rewrites.marked ? (
        <div className="grid gap-2">
          <h4 className="font-medium text-foreground">
            {some(rewrites.marked, 'record is', 'records are')} about a capability and worded by {data.service}
          </h4>
          <p className="text-xs text-muted-foreground">
            On your word a model writes each again for the capability. What it writes is refused when it still names{' '}
            {data.service}, and nothing is changed before you approve the text you see.
          </p>
          {!live && rewrites.to_ask ? (
            <div className="flex flex-wrap items-center gap-2">
              <Button size="sm" variant="secondary" disabled={!rewrites.can_start} onClick={() => setWriting(true)}>
                Write {rewrites.to_ask === 1 ? 'the proposal' : `the ${whole(rewrites.to_ask)} proposals`}
              </Button>
              {rewrites.why_not ? <span className="text-xs text-muted-foreground">{rewrites.why_not}</span> : null}
            </div>
          ) : null}
          {run && (live || rewrites.failed.length) ? (
            <div className="grid gap-2 rounded-lg border border-border p-3">
              <p className="text-foreground">
                {live ? 'A run is writing' : 'The last run finished'}
                {!live && run.ended_at ? ' ' : ''}
                {!live && run.ended_at ? <When value={run.ended_at} /> : null}: {whole(run.done)} of{' '}
                {some(run.total, 'record', 'records')} written
                {run.failed ? `, ${whole(run.failed)} refused` : ''}
                {run.cost !== null && run.cost !== undefined ? `, ${dollars(run.cost)}` : ''}.
              </p>
              {run.detail ? <p className="text-muted-foreground">{run.detail}</p> : null}
              {live ? (
                <div className="flex flex-wrap gap-2">
                  <Button
                    size="sm"
                    variant="secondary"
                    loading={busy === 'control'}
                    onClick={() =>
                      act('control', base + '/rewrites/control', { action: isAsking(run) ? 'stop' : 'resume' })
                    }
                  >
                    {isAsking(run) ? 'Stop' : 'Resume'}
                  </Button>
                  <Button
                    size="sm"
                    variant="ghost"
                    loading={busy === 'end'}
                    onClick={() => act('end', base + '/rewrites/control', { action: 'end' })}
                  >
                    End the run
                  </Button>
                </div>
              ) : null}
            </div>
          ) : null}
          {rewrites.failed.length ? (
            <Alert
              tone="warning"
              title={`${some(rewrites.failed.length, 'record has', 'records have')} no proposal: ${rewrites.failed
                .slice(0, 3)
                .map((row) => `${row.title} (${row.detail})`)
                .join('; ')}. The next run writes again.`}
            />
          ) : null}
          {rewrites.proposals.length ? (
            <>
              <div className="flex flex-wrap items-center gap-2">
                <span className="text-foreground">
                  {some(rewrites.proposals.length, 'proposal waits', 'proposals wait')} for you
                </span>
                <Button size="sm" disabled={!data.can || !rewriting.length} onClick={() => setApproving('reword')}>
                  Rewrite {rewriting.length === 1 ? 'it' : `these ${whole(rewriting.length)}`}
                </Button>
              </div>
              <ul className="grid gap-2">
                {rewrites.proposals.map((row) => (
                  <Rewrite
                    key={row.id}
                    project={project}
                    by={data.by}
                    row={row}
                    out={out.includes(row.id)}
                    there={there.includes(row.id)}
                    onOut={() => flip(out, setOut, row.id)}
                    onThere={() => flip(there, setThere, row.id)}
                    onAside={() => act('aside', `${base}/rewrites/${row.id}/aside`)}
                  />
                ))}
              </ul>
            </>
          ) : null}
        </div>
      ) : null}

      {data.batches.length ? (
        <div className="grid gap-1">
          <h4 className="font-medium text-foreground">What was carried out</h4>
          <ul className="grid gap-1">
            {data.batches.map((batch) => (
              <li key={batch.id} className="grid gap-1 rounded-md border border-border p-2">
                <div className="flex flex-wrap items-center gap-2">
                  <Button
                    size="sm"
                    variant="ghost"
                    aria-expanded={open === batch.id}
                    onClick={() => setOpen(open === batch.id ? null : batch.id)}
                  >
                    {batch.says}
                  </Button>
                  <span className="text-xs text-muted-foreground">
                    <When value={batch.decided_at} />:{' '}
                    {Object.entries(batch.states)
                      .map(([state, count]) => `${whole(count)} ${DONE[state] ?? state}`)
                      .join(', ')}
                  </span>
                  <span className="flex-1" />
                  {batch.state === 'applied' ? (
                    <Button size="sm" variant="ghost" onClick={() => setUndoing(batch)}>
                      Take it back
                    </Button>
                  ) : (
                    <Badge tone="neutral" size="sm">
                      Taken back
                    </Badge>
                  )}
                </div>
                {open === batch.id ? (
                  <ul className="grid gap-0.5 text-xs">
                    {batch.lines.map((line) => (
                      <li key={line.id} className="text-muted-foreground">
                        <span className="text-foreground">{line.title}</span>: {DID[line.action] ?? line.action},{' '}
                        {DONE[line.state] ?? line.state}
                        {line.detail ? `. ${line.detail}` : ''}
                      </li>
                    ))}
                  </ul>
                ) : null}
              </li>
            ))}
          </ul>
        </div>
      ) : null}

      {approving === 'close' ? (
        <Confirm
          title={`Close ${some(closing.length, 'record', 'records')} as work on ${data.service}?`}
          about={`Each Issue is closed on GitHub as not planned, with a comment that says ${data.by} is replacing ${data.service} and how to reopen it; each Epic and User Story is closed here. One that has open work under it by then is left and says why. You can take the batch back.`}
          action="Close them"
          run={() =>
            postJson(base + '/carrying/batches', {
              kind: 'close',
              digest: close.digest,
              skip: skipped(
                close.lines,
                close.lines.filter((line) => line.blocked),
              ),
            })
          }
          onClose={() => setApproving(null)}
          onDone={() => carried.reload()}
        />
      ) : null}
      {approving === 'labels' ? (
        <Confirm
          title={`Label ${some(labelling.length, 'issue', 'issues')} on GitHub?`}
          about={`The label “${labels.names.old}” is put on what is held for the old service and “${labels.names.new}” on what is the migration. A label the repository does not have is made. You can take the batch back, which takes the labels off.`}
          action="Label them"
          run={() =>
            postJson(base + '/carrying/batches', { kind: 'labels', digest: labels.digest, skip: skipped(labels.lines) })
          }
          onClose={() => setApproving(null)}
          onDone={() => carried.reload()}
        />
      ) : null}
      {approving === 'reword' ? (
        <Confirm
          title={`Rewrite ${some(rewriting.length, 'record', 'records')} for the capability?`}
          about={`${some(rewriting.length - moving.length, 'record gets', 'records get')} the title and the text you see, on GitHub too where it is an issue there, and ${rewriting.length - moving.length === 1 ? 'is' : 'are'} then no longer held for ${data.service}.${
            moving.length
              ? ` ${some(moving.length, 'is', 'are')} proposed in ${data.by}, where ${moving.length === 1 ? 'it waits' : 'they wait'} for that project's own approval, and closed here with a pointer.`
              : ''
          } You can take the batch back, which puts the texts back.`}
          action="Rewrite them"
          run={() =>
            postJson(base + '/carrying/batches', {
              kind: 'reword',
              digest: rewrites.digest,
              skip: skipped(rewrites.proposals),
              there: moving.map((row) => row.id),
            })
          }
          onClose={() => setApproving(null)}
          onDone={() => carried.reload()}
        />
      ) : null}
      {writing ? (
        <Confirm
          title={`Write ${some(rewrites.to_ask, 'proposal', 'proposals')}?`}
          about={`${rewrites.model?.model ?? 'The model that writes'} is asked to write each record again for the capability. The title and the text of each are sent. It counts toward what this project's reviews may cost. Nothing is changed by it: each proposal is shown before and after, and waits for you.`}
          action="Write them"
          run={() => postJson(base + '/rewrites/runs')}
          onClose={() => setWriting(false)}
          onDone={() => carried.reload()}
        />
      ) : null}
      {undoing ? (
        <Confirm
          title={`Take back “${undoing.says}”?`}
          about="What was closed is opened again, on GitHub too where it was closed there; a label comes off; a text is put back as it was. What cannot be put back is kept and says why."
          action="Take it back"
          run={() => postJson(`${root}/batches/${undoing.id}/undo`)}
          onClose={() => setUndoing(null)}
          onDone={() => carried.reload()}
        />
      ) : null}
    </div>
  );
}
