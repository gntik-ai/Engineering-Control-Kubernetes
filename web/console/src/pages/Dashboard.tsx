import { Card, CardBody, CardHeader, CardTitle, Link, Page } from '@gntik-ai/ui';
import { BASE, SUPERVISOR, statsUrl } from '../router';
import { Rollout } from './Rollout';

export function DashboardPage() {
  return (
    <Page title="Administrator Console">
      <div className="grid gap-4 sm:grid-cols-2">
        <Card>
          <CardHeader>
            <CardTitle>Operations</CardTitle>
          </CardHeader>
          <CardBody className="grid gap-3">
            <Link href={SUPERVISOR}>Supervisor</Link>
          </CardBody>
        </Card>
        <Card>
          <CardHeader>
            <CardTitle>Projects and usage</CardTitle>
          </CardHeader>
          <CardBody className="grid gap-3">
            <Link href={BASE + '/projects'}>Projects</Link>
            <Link href={BASE + '/budgets'}>Budgets</Link>
            <Link href={statsUrl()}>Global Settings → Stats</Link>
          </CardBody>
        </Card>
      </div>
      <div className="mt-4">
        <Rollout />
      </div>
    </Page>
  );
}
