# Releasing

Each version gets one GitHub release, tagged with the plain version number (`2.3.1`, not `v2.3.1`). The release holds the changelog and the Helm chart.

1. In the pull request, bump `version` and `appVersion` in `charts/postconfirm/Chart.yaml` to the new version. Merge it.
2. Draft a release on GitHub. Set its tag to the new version, target `main`, and title it with the version.
3. Write the notes: what changed in the milter and in the chart, and anything an operator must do on upgrade, such as a new config key, values key or database change. End with a full changelog link: `https://github.com/ietf-tools/postconfirm/compare/<previous>...<new>`.
4. Publish the release. That creates the tag, which starts two workflows:
   - **Build multi arch Docker Image with separate Github Runners** pushes `ghcr.io/ietf-tools/postconfirm:<version>`.
   - **Release Charts** checks that the chart version matches the tag, attaches `postconfirm-<version>.tgz` to the release, and adds it to `index.yaml` on `gh-pages`.

The chart's image tag defaults to its `appVersion`, so wait for the image build to finish before deploying the new chart.

If **Release Charts** fails, fix the cause and run it again from the Actions tab with the release's tag. It replaces the chart on the release and its entry in the index.
