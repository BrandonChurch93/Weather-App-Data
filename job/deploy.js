// Hands one bundle to GitHub Pages and waits for Pages' own word on it.
//   Called from job.yml by actions/github-script: require('./job/deploy.js')({ github, core, context })
//   ARTIFACT  the bundle's name in this run     TASK  rain, now or forecast
// Why this and not actions/deploy-pages alone: that action names every deployment by the
// commit's hash, so all deployments of one commit carry one ID, and the "success" it reads
// back 5 seconds later can be an older deployment's. From Dec 8, 2026, 22:58 UTC, Pages took
// 495 such deployments, said "succeed" to each, and changed nothing on the site. Here each
// deployment has an ID of its own, so the status read back is this deployment's.
const crypto = require('crypto');

const ENDS = { succeed: true, deployment_failed: false, deployment_content_failed: false, deployment_cancelled: false, deployment_lost: false };

module.exports = async ({ github, core, context }) => {
  const { owner, repo } = context.repo;
  const name = process.env.ARTIFACT;
  const list = await github.rest.actions.listWorkflowRunArtifacts({ owner, repo, run_id: context.runId, name, per_page: 10 });
  const found = list.data.artifacts.filter((a) => !a.expired).sort((a, b) => (a.created_at < b.created_at ? 1 : -1))[0];
  if (!found) throw new Error(`the bundle ${name} is not there`);
  // 40 hex characters, the form of a commit's hash, different for every run, attempt and task
  const version = crypto.createHash('sha1').update(`${context.sha} ${context.runId} ${process.env.GITHUB_RUN_ATTEMPT} ${process.env.TASK}`).digest('hex');
  const token = await core.getIDToken();
  const made = await github.request('POST /repos/{owner}/{repo}/pages/deployments', { owner, repo, artifact_id: found.id, pages_build_version: version, oidc_token: token });
  const id = made.data.id || version;
  console.log(`MEASURE deploy task=${process.env.TASK} bundle=${found.id} id=${id} commit=${context.sha.slice(0, 8)}`);
  const began = Date.now();
  let last = '';
  while (Date.now() - began < 180000) {
    await new Promise((done) => setTimeout(done, 5000));
    let status = '';
    try {
      status = (await github.request('GET /repos/{owner}/{repo}/pages/deployments/{id}', { owner, repo, id })).data.status;
    } catch (e) {
      status = `no answer (${e.status || e.message})`;
    }
    if (status !== last) console.log(`MEASURE deploy status=${status} afterSeconds=${Math.round((Date.now() - began) / 1000)}`);
    last = status;
    if (status in ENDS) {
      if (!ENDS[status]) throw new Error(`Pages ended this deployment as ${status}`);
      return;
    }
  }
  throw new Error(`Pages did not end this deployment in 180 seconds; its last word was ${last}`);
};
