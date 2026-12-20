Installation
============

Stingray Explorer supports source checkouts and a locally built, self-contained
macOS arm64 beta. A packaged application includes its Python scientific
runtime; running it does not require a separate Python, Node.js or Pixi
installation. See :doc:`packaging` for the native macOS, Linux and Windows
build commands and the qualification requirements for each platform.

Developer-signed, notarized installers are not yet published. Local packaged
acceptance and acceptance on a fresh machine are separate release checks.

Requirements
------------

* `Pixi <https://pixi.sh/>`_, which installs Python, Stingray and the rest of
  the scientific stack from conda-forge. The same environment also provides
  Node.js.
* `Git LFS <https://git-lfs.com/>`_, for the sample data under ``files/data/``
  and the application images.

Set up a checkout
-----------------

.. code-block:: bash

   git lfs install
   git clone https://github.com/StingraySoftware/StingrayExplorer.git
   cd StingrayExplorer
   pixi install --locked
   pixi run --locked setup

The setup task runs ``npm ci`` followed by
``node node_modules/electron/install.js`` using the locked Node runtime.
The Electron npm package requires this explicit binary installation. A
separate ``npm install`` or ``npx install-electron`` is unnecessary.

Start the application
---------------------

.. code-block:: bash

   pixi run --locked npm run dev

Electron starts the Python service itself, on a free loopback port, with
credentials created for that launch. Starting the service by hand as a separate
process is not supported, because it could not share those credentials or the
file permissions granted through native dialogs.

For source development on Linux systems where Chromium's sandbox cannot
start, the existing explicit ``pixi run --locked npm run dev:linux`` command
uses the development sandbox override. Packaged application qualification
requires the normal production sandbox.

Sample data
-----------

``files/data/`` holds small example files for trying the application:

* ``monol_testA.evt`` and its calibrated variants are small simulated event
  lists;
* ``lcurveA.fits`` and ``lcurve_new.fits`` are simulated binned light curves.
* ``xte_test.evt.gz`` is a small RXTE-format event list.
* Start with ``xte_gx_test.evt.gz`` for the worked example in the data guide.
  This RXTE PCA observation of M82 ULX includes 3,518 event rows.

``files/data/DATA_README.txt`` describes every file, including the 2.4 GB
NICER observation of MAXI J1820+070 used in the Stingray tutorials, which is
not tracked and can be downloaded from https://zenodo.org/record/6785435.
