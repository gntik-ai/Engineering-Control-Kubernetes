import { Badge, Card, CardBody, CardHeader, CardTitle, Link } from '@gntik-ai/ui';
import { apiUrl, useResource } from '../api';
import { LoadError } from '../parts';
import { connectionsUrl } from '../router';
import { some, whole } from './ChoiceRun';

interface Followed {
  id: string;
  connection: string;
  service: string;
  of: string;
  by: string;
  stage: string;
  says: string;
  cutover_on: string | null;
  tests: { count: number; files: string[] };
  /** How much of the old service is covered by finished work of the new one, 0 to 1. */
  readiness: number | null;
  capabilities: { total: number; finished: number; planned: number; nothing: number; unknown: number };
  unsorted: number;
  waiting: number;
  in_the_way: string[];
  ready: boolean;
}
interface Listed {
  replacements: Followed[];
  replacing?: { id: string; service: string; of: string; says: string }[];
}

function One({ row, withProject }: { row: Followed; withProject: boolean }) {
  return (
    <li className="grid gap-1 rounded-lg border border-border p-3">
      <div className="flex flex-wrap items-center gap-2">
        <Link href={connectionsUrl(row.of, row.connection) + '#replaces'} className="font-medium">
          {row.by} replaces {row.service}
          {withProject ? ` of ${row.of}` : ''}
        </Link>
        <Badge tone={row.stage === 'planned' ? 'neutral' : 'warning'} size="sm">
          {row.says}
        </Badge>
        {row.cutover_on ? <span className="text-xs text-muted-foreground">cut-over on {row.cutover_on}</span> : null}
        {row.waiting ? (
          <Badge tone="info" size="sm">
            {some(row.waiting, 'thing waits', 'things wait')} for you
          </Badge>
        ) : null}
      </div>
      <p className="text-foreground">
        {row.capabilities.total
          ? `${whole(row.capabilities.finished)} of ${some(row.capabilities.total, 'capability', 'capabilities')} covered by finished work${
              row.readiness === null ? '' : ` (${Math.round(row.readiness * 100)}%)`
            }.`
          : 'What it does is not listed yet.'}{' '}
        {row.tests.count ? `${some(row.tests.count, 'test file names', 'test files name')} it.` : ''}
      </p>
      {row.ready ? (
        <p className="text-foreground">Nothing known stands in the way of the cut-over.</p>
      ) : (
        <>
          <p className="text-xs text-muted-foreground">
            {row.stage === 'cut_over' || row.stage === 'retired'
              ? 'Still open after the cut-over:'
              : 'In the way of the cut-over:'}
          </p>
          <ul className="grid gap-0.5 text-sm">
            {row.in_the_way.map((line) => (
              <li key={line} className="text-foreground">
                {line}
              </li>
            ))}
          </ul>
        </>
      )}
    </li>
  );
}

/** A project's replacements, on its Dashboard: where each stands and what is in the way. */
export function Following({ project }: { project: string }) {
  const found = useResource<Listed>(apiUrl('projects/' + encodeURIComponent(project) + '/replacements'), 60000, {
    keepPreviousData: true,
  });
  const data = found.data;
  if (!data || (!data.replacements.length && !data.replacing?.length)) return <LoadError resource={found} />;
  return (
    <Card id="replacements" className="scroll-mt-20">
      <CardHeader>
        <CardTitle>Services being replaced</CardTitle>
      </CardHeader>
      <CardBody className="grid gap-2 text-sm">
        <LoadError resource={found} />
        <ul className="grid gap-2">
          {data.replacements.map((row) => (
            <One key={row.id} row={row} withProject={false} />
          ))}
        </ul>
        {(data.replacing ?? []).map((row) => (
          <p key={row.id} className="text-foreground">
            This project replaces {row.service} of <Link href={connectionsUrl(row.of) + '#replaces'}>{row.of}</Link>:{' '}
            {row.says.toLowerCase()}. It is followed there.
          </p>
        ))}
      </CardBody>
    </Card>
  );
}

/** Every replacement, on the page of all projects. Nothing where none stands. */
export function AllReplacements() {
  const found = useResource<Listed>(apiUrl('replacements'), 60000, { keepPreviousData: true });
  const data = found.data;
  if (!data || !data.replacements.length) return null;
  return (
    <Card>
      <CardHeader>
        <CardTitle>Services being replaced</CardTitle>
      </CardHeader>
      <CardBody className="text-sm">
        <ul className="grid gap-2">
          {data.replacements.map((row) => (
            <One key={row.id} row={row} withProject />
          ))}
        </ul>
      </CardBody>
    </Card>
  );
}
