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
  PasswordInput,
  Switch,
} from '@gntik-ai/ui';
import { useEffect, useState } from 'react';
import { apiUrl, postJson, useResource, type MergeRule, type WithoutAsking } from '../api';
import { LoadError } from '../parts';
import { useSubmit } from './ProjectDialogs';

/** What the platform may do with a project's changes without asking: open the pull request
 * when the reader passed a change, and merge when GitHub's checks are green. */
export function WithoutAskingCard({ project }: { project: string }) {
  const path = `projects/${encodeURIComponent(project)}/without-asking`;
  const settings = useResource<WithoutAsking>(apiUrl(path));
  const rule = useResource<MergeRule>(apiUrl(`projects/${encodeURIComponent(project)}/merge-rule`));
  const stored = settings.data;
  const [publish, setPublish] = useState(false);
  const [merge, setMerge] = useState(false);
  const [amend, setAmend] = useState(false);
  const [follow, setFollow] = useState(false);
  const [password, setPassword] = useState('');
  useEffect(() => {
    if (!stored) return;
    setPublish(stored.publish_unasked);
    setMerge(stored.merge_unasked);
    setAmend(Boolean(stored.amend_unasked));
    setFollow(Boolean(stored.follow_unasked));
  }, [stored]);
  const save = useSubmit(
    () =>
      postJson(path, {
        publish_unasked: publish,
        merge_unasked: merge,
        amend_unasked: amend,
        follow_unasked: follow,
        current_password: password,
      }),
    () => {
      setPassword('');
      settings.reload();
    },
  );
  const changed =
    Boolean(stored) &&
    (publish !== stored?.publish_unasked ||
      merge !== stored?.merge_unasked ||
      amend !== Boolean(stored?.amend_unasked) ||
      follow !== Boolean(stored?.follow_unasked));
  const asks =
    stored && !stored.publish_unasked && !stored.merge_unasked && !stored.amend_unasked && !stored.follow_unasked;
  // Merging what is green is what the platform does unless it is turned off: no warning.
  const mergesOnly =
    stored && stored.merge_unasked && !stored.publish_unasked && !stored.amend_unasked && !stored.follow_unasked;
  return (
    <Card>
      <CardHeader>
        <CardTitle>Without asking you</CardTitle>
        <div className="ml-auto flex items-center gap-2">
          {stored ? (
            <Badge tone={asks || mergesOnly ? 'neutral' : 'warning'} size="sm">
              {asks
                ? 'You are asked every time'
                : mergesOnly
                  ? 'Merges what is green, asks for the rest'
                  : 'More goes without asking'}
            </Badge>
          ) : null}
        </div>
      </CardHeader>
      <CardBody className="grid gap-4">
        <p className="text-[13px] text-muted-foreground">
          What the platform may do with a change of this project by itself. It holds for the flows that fix a bug or
          deliver an issue. Whatever is set here, every change is read by an agent of the other subscription, its tests
          are compared with before the change and it is scanned for secrets before it is published; GitHub’s checks on
          the pull request are followed, and what is red is repaired on the same pull request.
        </p>
        <LoadError resource={settings} />
        {save.problem ? <Alert tone="destructive" title={save.problem} /> : null}
        <div className="grid gap-3">
          <Switch
            label="Open the pull request when the reader has passed the change"
            checked={publish}
            onCheckedChange={setPublish}
          />
          <p className="-mt-2 text-[12px] text-muted-foreground">
            Off: the run waits and you publish the change or discard it. On: you are still asked about a change that
            came to the decision in doubt.
          </p>
          <Switch label="Merge the pull request when GitHub’s checks are green" checked={merge} onCheckedChange={setMerge} />
          <p className="-mt-2 text-[12px] text-muted-foreground">
            On, unless you turn it off: the platform merges, and only what is green at that moment. The checks are read
            again right before the merge; what is red is repaired on the same pull request first. A pull request GitHub
            ran no checks on, one a person asked to be changed on GitHub, a draft and one that conflicts wait for your
            word all the same. Off: the run waits once the checks are green and you merge it from the run&rsquo;s page
            or leave it open. Either way, do not merge a pull request of the platform by hand on GitHub.
          </p>
          {rule.data ? (
            <Alert
              id="merge-rule"
              tone={rule.data.requires === false ? 'warning' : 'info'}
              title={rule.data.requires === false ? 'A merge by hand is not stopped by GitHub' : `On GitHub: ${rule.data.branch}`}
            >
              {rule.data.said}
            </Alert>
          ) : null}
          <Switch
            label="The supervisor may change which steps a run takes"
            checked={amend}
            onCheckedChange={setAmend}
          />
          <p className="-mt-2 text-[12px] text-muted-foreground">
            Off: when the supervisor wants a step of one run passed, a task put before another or the run sent back, it
            asks you. On: it does so itself. Either way the run&rsquo;s flow with the change is checked like a flow that
            is saved, and what would let a change go unread, untested, unscanned or undecided is refused.
          </p>
          <Switch
            label="Take a run up again when its pull request is left without one"
            checked={follow}
            onCheckedChange={setFollow}
          />
          <p className="-mt-2 text-[12px] text-muted-foreground">
            Off: a run that failed after it opened a pull request stays ended until you take it up from its page.
            On: every ten minutes the platform looks at such pull requests and takes the run up at its pull request:
            a check GitHub cancelled is started again, what is green is merged, what is red is repaired while the run
            has repairs left, and a pull request somebody merged is followed to staging. Twice at most for a run by
            itself, then it is in your inbox. A repair that follows is an agent&rsquo;s work and spends.
          </p>
        </div>
        <Field className="max-w-sm">
          <FieldLabel>Your password, to confirm</FieldLabel>
          <PasswordInput
            name="current_password"
            autoComplete="current-password"
            maxLength={128}
            value={password}
            onValueChange={setPassword}
          />
          <FieldDescription>
            It holds from the next decision on, also for runs under way.
            {stored?.changed_at ? ` Last changed ${new Date(stored.changed_at).toLocaleString()}.` : ''}
          </FieldDescription>
        </Field>
        <div className="flex flex-wrap gap-2">
          <Button loading={save.pending} disabled={!password || !changed} onClick={() => void save.submit()}>
            Save
          </Button>
        </div>
      </CardBody>
    </Card>
  );
}
