"""Bounded independent readback of genuine native Windows NICER partial ingestion."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
from zipfile import ZipFile

START = 55_950_593
COUNT = 131_072
NAME = 'nicer_large_native_selected'
SOURCE_SIZE = 4_364_369_280
TOTAL_ROWS = 111_901_188
SOURCE_SHA = '7d4f165bf6ba07339952ccfc8ef7cb25076a018ee83f51350a50648b437aed50'
ROW_SHA = 'e447612b14cf32cb04611bebe570ce5579a798c1da3d0ecd7a85c37fa314235f'
RELATIVE = 'mission-observations/nicer/1200120106-zenodo-v1/ni1200120106_0mpu7_cl_bary.evt'


def sha256(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def identity(stat):
    return {'bytes': stat.st_size, 'device': stat.st_dev, 'inode': stat.st_ino,
            'mtime_ns': stat.st_mtime_ns, 'ctime_ns': stat.st_ctime_ns}


def guarded_identity(stat):
    return {**identity(stat), 'mode': stat.st_mode, 'nlink': stat.st_nlink}


def native_ntfs_id(stream):
    """Independent Win32 extended volume identity and complete 128-bit file ID."""
    import ctypes
    from ctypes import wintypes
    import msvcrt

    class FileIdInfo(ctypes.Structure):
        _fields_ = [('VolumeSerialNumber', ctypes.c_ulonglong), ('FileId', ctypes.c_ubyte * 16)]

    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    get_info = kernel.GetFileInformationByHandleEx
    get_info.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    get_info.restype = wintypes.BOOL
    result = FileIdInfo()
    if not get_info(msvcrt.get_osfhandle(stream.fileno()), 18, ctypes.byref(result), ctypes.sizeof(result)):
        raise ctypes.WinError(ctypes.get_last_error())
    fileid = bytes(result.FileId)
    return {'volume_serial': result.VolumeSerialNumber, 'fileid_hex': fileid.hex(),
            'fileid_little_endian_integer': int.from_bytes(fileid, 'little')}


def checked_open_identity(source, stream, path_identity):
    """Require a stable path and the same pinned file in each stat representation."""
    assert guarded_identity(source.stat()) == path_identity
    handle_identity = guarded_identity(os.fstat(stream.fileno()))
    native_id = None
    if sys.platform == 'win32':
        # Actual fixed NTFS Python path.stat reports creation time as ctime,
        # while fstat reports the opened handle's change time. Require exact
        # common fields, both independent handles' full metadata and complete
        # native file IDs. The caller separately compares *all* path and handle
        # fields (including their distinct ctime values) before and after read.
        for field in ('bytes', 'device', 'inode', 'mtime_ns', 'mode', 'nlink'):
            assert handle_identity[field] == path_identity[field], field
        native_id = native_ntfs_id(stream)
        assert native_id['volume_serial'] == path_identity['device']
        assert native_id['fileid_little_endian_integer'] == path_identity['inode']
        with source.open('rb') as independent:
            assert guarded_identity(os.fstat(independent.fileno())) == handle_identity
            assert native_ntfs_id(independent) == native_id
    else:
        assert handle_identity == path_identity
    assert guarded_identity(source.stat()) == path_identity
    return handle_identity, native_id


def verify_transfer(source, receipt_path):
    """Use the one actual NTFS copy receipt without rescanning the observation."""
    assert sys.platform == 'win32' and source.is_absolute() and receipt_path.is_absolute()
    receipt = json.loads(receipt_path.read_text(encoding='utf-8-sig'))
    assert receipt['volume']['drive_type'] == 3
    assert receipt['volume']['filesystem'].upper() == 'NTFS'
    rows = [row for row in receipt['files'] if row['relative'].replace('\\', '/') == RELATIVE]
    assert len(rows) == 1
    row = rows[0]
    assert os.path.normcase(os.path.abspath(row['destination'])) == os.path.normcase(os.path.abspath(source))
    assert row['verified_source_sha256'] == row['sha256'] == SOURCE_SHA
    current = identity(source.stat())
    assert current == row['identity'] and current['bytes'] == SOURCE_SIZE
    return {'source_sha256_previously_verified': SOURCE_SHA,
            'transfer_receipt_sha256': sha256(receipt_path), 'source_path': str(source),
            'volume': receipt['volume'], 'identity': {key: str(value) for key, value in current.items()}}


def read_source(source):
    """Read only measured FITS records in the chosen half-open row range.

    Obtain the row layout and offsets from the original Astropy headers and
    read exactly one contiguous 5,111,808-byte block. No full EVENTS array,
    memory map, file hash or checksum traversal is performed here. The full
    source hash and HDU checksums were independently verified at acquisition.
    """
    from astropy.io import fits
    import numpy as np

    before = guarded_identity(source.stat())
    assert before['bytes'] == SOURCE_SIZE
    with source.open('rb') as stream, fits.open(stream, mode='readonly', memmap=False, lazy_load_hdus=True) as original:
        pinned = checked_open_identity(source, stream, before)
        event_hdu = original['EVENTS']
        header = event_hdu.header
        assert header['TELESCOP'] == 'NICER' and header['INSTRUME'] == 'XTI'
        assert header['OBS_ID'] == '1200120106' and header['OBJECT'] == 'MAXI_J1820+070'
        assert header['NAXIS2'] == TOTAL_ROWS and header['NAXIS1'] == 39
        assert header['CHECKSUM'] == '5hUIAhRI6hRIAhRI' and str(header['DATASUM']).strip() == '912601707'
        assert header['TIMESYS'] == 'TDB' and header['TIMEREF'] == 'SOLARSYSTEM'
        assert header['TIMEUNIT'] == 's' and header['TIMEZERO'] == 0 and header['TIMEPIXR'] == 0
        assert header['MJDREFI'] == 56658 and header['MJDREFF'] == 0.000777592592592593
        assert header['TIMEDEL'] == 4e-08 and header['PLEPHEM'] == 'JPL-DE430'
        for name in ('TIME', 'PI', 'DET_ID'):
            column = event_hdu.columns[name]
            assert column.bscale in (None, 1) and column.bzero in (None, 0)
        assert event_hdu.columns['TIME'].unit == 's'
        row_dtype = event_hdu.columns.dtype.newbyteorder('>')
        assert row_dtype.itemsize == header['NAXIS1']
        byte_offset = event_hdu.fileinfo()['datLoc'] + START * row_dtype.itemsize
        stream.seek(byte_offset)
        raw = stream.read(COUNT * row_dtype.itemsize)
        assert len(raw) == 5_111_808 and hashlib.sha256(raw).hexdigest() == ROW_SHA
        rows = np.frombuffer(raw, dtype=row_dtype)
        shift = np.longdouble(header['TIMEZERO']) + (np.longdouble('0.5') - np.longdouble(header['TIMEPIXR'])) * np.longdouble(header['TIMEDEL'])
        times = np.asarray(rows['TIME'], dtype=np.longdouble) + shift
        pi = np.array(rows['PI'])
        detector = np.array(rows['DET_ID'])
        gti_hdu = original['GTI']
        assert gti_hdu.header['TIMEUNIT'] == 's' and gti_hdu.header['TIMEZERO'] == 0
        assert gti_hdu.header['CHECKSUM'] == 'GVcFGSZDGSbDGSZD'
        assert str(gti_hdu.header['DATASUM']).strip() == '1182236171'
        gtis = np.column_stack((gti_hdu.data['START'], gti_hdu.data['STOP'])).astype(np.longdouble)
        gtis += np.longdouble(gti_hdu.header['TIMEZERO'])
        assert len(gtis) == 1546 and len(times) == COUNT
        assert (np.min(pi), np.max(pi)) == (20, 1466)
        clock = {key: header[key] for key in ('OBS_ID', 'OBJECT', 'TELESCOP', 'INSTRUME', 'TIMESYS', 'TIMEREF',
                                              'MJDREFI', 'MJDREFF', 'TIMEZERO', 'TIMEPIXR', 'TIMEDEL', 'TIMEUNIT', 'PLEPHEM')}
        mjdref = np.longdouble(header['MJDREFI']) + np.longdouble(header['MJDREFF'])
        # The complete EVENTS array must remain lazy throughout the direct read.
        assert 'data' not in event_hdu.__dict__
        assert checked_open_identity(source, stream, before) == pinned
    assert guarded_identity(source.stat()) == before
    # JSON integers for native volume IDs/timestamps would lose their exact
    # representation in the JavaScript continuation; retain decimal strings.
    source_guard = {'path': {key: str(value) for key, value in before.items()},
                    'descriptor': {key: str(value) for key, value in pinned[0].items()},
                    'native_file_id': ({key: str(value) for key, value in pinned[1].items()}
                                       if pinned[1] is not None else None),
                    'independent_readonly_path_handle_verified': pinned[1] is not None,
                    'complete_path_and_handle_metadata_stable': True}
    receipt = {'source_sha256_previously_verified': SOURCE_SHA, 'source_bytes': SOURCE_SIZE, 'clock': clock,
               'observation_id': '1200120106', 'total_source_rows': TOTAL_ROWS, 'start_index': START,
               'stop_index_exclusive': START + COUNT, 'selected_rows': COUNT, 'gtis': len(gtis),
               'bounded_event_bytes_read': len(raw), 'row_slice_byte_offset': byte_offset, 'row_slice_sha256': ROW_SHA,
               'first_time': str(times[0]), 'last_time': str(times[-1]), 'mjdref': str(mjdref),
               'timepixr_center_offset_s': str(shift), 'np_longdouble_mantissa_bits': int(np.finfo(np.longdouble).nmant),
               'full_events_array_loaded': False, 'full_source_hash_repeated': False,
               'source_identity_guard': source_guard}
    return times, pi, detector, gtis, mjdref, shift, receipt


def check(root, source, output, evidence_path, transfer_path):
    from astropy.io import fits
    import numpy as np
    import stingray

    transfer = verify_transfer(source, transfer_path)
    evidence = json.loads(evidence_path.read_text(encoding='utf-8'))
    assert evidence['sourceSha256PreviouslyVerified'] == SOURCE_SHA
    assert evidence['transfer_proof'] == transfer
    saved = next(record for record in evidence['records'] if 'archivedSha256' in record)
    project = output / 'large-selected.srproj'
    assert sha256(project) == saved['archivedSha256']
    times, pi, detector, gtis, mjdref, shift, receipt = read_source(source)
    sys.path.insert(0, str(root / 'python-backend'))
    from services.project_archive import ArrayReader, verify
    from services.project_service import decode

    with ZipFile(project) as archive:
        manifest = verify(archive, allocating=True)
        state = decode(manifest['state'], arrays=ArrayReader(archive, manifest))
    actual = state['event_data'][NAME]
    np.testing.assert_array_equal(actual.time, times)
    np.testing.assert_array_equal(actual.pi, pi)
    np.testing.assert_allclose(actual.energy, pi / 100, rtol=0, atol=2e-15)
    np.testing.assert_array_equal(actual.gti, gtis)
    np.testing.assert_array_equal(actual.detector_id, detector)
    if getattr(actual, 'det_id', None) is not None:
        np.testing.assert_array_equal(actual.det_id, detector)
    np.testing.assert_array_equal(actual.mjdref, mjdref)
    np.testing.assert_array_equal(actual.dt, np.longdouble(receipt['clock']['TIMEDEL']))
    np.testing.assert_array_equal(actual.timezero, shift)
    assert str(actual.mission).casefold() == 'nicer' and str(actual.instr).casefold() == 'xti'
    assert str(actual.timesys).casefold() == 'tdb' and str(actual.timeref).casefold() == 'solarsystem'
    assert str(actual.ephem).casefold().removeprefix('jpl-') == 'de430'
    saved_header = fits.Header.fromstring(actual.header) if isinstance(actual.header, str) else actual.header
    assert isinstance(saved_header, fits.Header)
    for key, value in receipt['clock'].items():
        assert saved_header[key] == value, key
    assert saved_header['NAXIS2'] == TOTAL_ROWS and saved_header['CHECKSUM'] == '5hUIAhRI6hRIAhRI'
    assert str(saved_header['DATASUM']).strip() == '912601707'
    assert manifest['stingray_version'] == stingray.__version__
    catalogue = saved['catalogue']
    dataset_id = manifest['event_ids'][NAME]
    assert catalogue['dataset_id'] == saved['datasetId'] == dataset_id
    assert catalogue['n_events'] == COUNT and catalogue['has_detector_id']
    assert catalogue['gti_count'] == len(gtis)
    np.testing.assert_array_equal(catalogue['time_range'], [float(times.min()), float(times.max())])
    assert str(catalogue['mission']).casefold() == 'nicer'
    assert transfer == verify_transfer(source, transfer_path)
    result = {**receipt, 'transfer_proof': transfer, 'exact_time_pi_detector_gtis': True,
              'exact_clock_and_metadata': True, 'energy_absolute_tolerance_kev': 2e-15,
              'maximum_energy_absolute_error_kev': float(np.max(np.abs(actual.energy - pi / 100))),
              'stingray_version': stingray.__version__, 'project_sha256': saved['archivedSha256'],
              'dataset_id': dataset_id, 'independent_checker_sha256': sha256(Path(__file__))}
    with (output / 'independent-large-check.json').open('x') as stream:
        json.dump(result, stream, indent=2, allow_nan=False)
    print(json.dumps(result, indent=2, allow_nan=False))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--receipt', type=Path)
    parser.add_argument('--source-transfer-receipt', type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--verify-transfer-only', action='store_true')
    mode.add_argument('--verify-source-only', action='store_true')
    options = parser.parse_args()
    if options.verify_source_only:
        print(json.dumps(read_source(options.source)[-1], indent=2, allow_nan=False))
    elif options.verify_transfer_only:
        assert options.source_transfer_receipt
        print(json.dumps(verify_transfer(options.source, options.source_transfer_receipt), indent=2, allow_nan=False))
    else:
        assert options.root and options.output and options.receipt and options.source_transfer_receipt
        check(options.root, options.source, options.output, options.receipt, options.source_transfer_receipt)
