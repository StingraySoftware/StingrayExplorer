/** Test-only paths to the independently verified optional mission observations. */
import { join } from 'node:path';

const nasRoot = process.env.STINGRAY_TEST_NAS_ROOT || '/Volumes/data/StingrayExplorer';
const observations = join(nasRoot, 'mission-observations');

export const NICER_TUTORIAL = join(observations, 'nicer', '1200120106-zenodo-v1', 'ni1200120106_0mpu7_cl_bary.evt');
export const NUSTAR_FPMA = join(observations, 'nustar', '30001023002', 'nu30001023002A01_cl.evt.gz');
