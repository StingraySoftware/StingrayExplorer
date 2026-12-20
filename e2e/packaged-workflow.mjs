/** Native packaged core acceptance. Keep the independent frozen-only checker separately reachable. */
if (process.argv.includes('--source') || process.argv.includes('--plan')) {
  const { runPackagedQualification } = await import('./packaged-qualification.mjs');
  await runPackagedQualification('packaged');
} else {
  await import('./core-native-workflow.mjs');
}
