/** Native packaged Assessment acceptance or the separate frozen/source qualification. */
if (process.argv.includes('--source') || process.argv.includes('--plan') || process.argv.includes('--frozen-only')) {
  const { runPackagedQualification } = await import('./packaged-qualification.mjs');
  process.argv = process.argv.filter(argument => argument !== '--frozen-only');
  await runPackagedQualification('assessment');
} else {
  await import('./assessment-native-workflow.mjs');
}
