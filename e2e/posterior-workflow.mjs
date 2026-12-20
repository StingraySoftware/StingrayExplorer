/** Native packaged desktop or existing measured source/frozen qualification. */
const native = process.argv.includes('--app') && process.argv.includes('--tools-dir') &&
  !process.argv.includes('--frozen-backend') && !process.argv.includes('--source') && !process.argv.includes('--plan');
if (native) {
  await import('./native-posterior-workflow.mjs');
} else {
  const requested = process.argv.indexOf('--frozen-backend');
  if (requested >= 0) process.argv.splice(requested, 1);
  const { runPackagedQualification } = await import('./packaged-qualification.mjs');
  await runPackagedQualification('posterior');
}
