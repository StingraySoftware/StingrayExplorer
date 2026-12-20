Bayesian PSD inference
======================

The **Modeling → MCMC Fitting** page samples the parameters of a stored PSD
fit. It uses the same preset or component combination, frequency bins, normalization and
temporal averaging factor as :doc:`modeling`. For a verified grouped fit,
the Gamma shape is the temporal averaging factor multiplied by each
group's original Fourier count. Both the grouped spectrum and its original
parent must remain available when sampling. Fixed parameters keep
their recorded values. At least one parameter must be free.

The saved fit's native observed powers and verified power evaluation
encoding are retained throughout sampling and export. Where the fit records
nearest-float64 model evaluation, the posterior uses those same evaluation
values and preserves the exact native observed powers in its scientific
record. A renderer preview does not authorize sampling or full-chain export.

Select the stored fit, declare a prior for every free parameter, choose the
sampling controls and run the sampler. Selecting a fit records its immutable
identity and the identity of its source spectrum. Changing that selection or
replacing the backend invalidates an older response's authority over the
current workspace.

Explicit priors
---------------

Optimizer bounds and Bayesian priors have different meanings. Prior controls
start separately from the optimizer settings. The interface offers a deliberate
action to copy fit bounds as uniform priors; review those bounds before
sampling. Priors can also be wider than the original optimizer bounds. The
stored fitted value must lie within the chosen prior support.

Choose a proper prior on a finite interval.

* A **uniform** prior has density ``1 / (upper - lower)`` on its support.
* A **log-uniform** prior has density
  ``1 / (parameter * log(upper / lower))`` and requires positive bounds.
* A **truncated normal** prior uses the mean and standard deviation of the
  Gaussian before restricting it to the selected interval.
* A **truncated Cauchy** prior uses the median and half width at half maximum
  of the original Cauchy density. It retains heavier tails within the bounds.

For either truncated distribution the location must be within the bounds
and the scale must be positive. Both inputs use the physical units of the
parameter. The density is divided by the probability of the allowed interval.
Changing the bounds can therefore change the effective center and spread.

Noise, bend and cutoff frequencies and each Lorentzian width must be
positive. Amplitudes, centroids and index increases must be nonnegative.
Only the power-law index may be negative. Allow at least two walkers per
free parameter, including 34 walkers for the largest 17-parameter model.
Check for switching of peak labels across walkers. Priors are declared
data, never executable expressions. Their units follow the physical parameter
conventions of the parent fit.

Likelihood and sampling coordinates
-----------------------------------

The physical-coordinate posterior is proportional to the independently checked
normalized Gamma likelihood multiplied by the declared priors:

.. math::

   p(\theta\mid P) \propto
   \prod_i \operatorname{Gamma}\left(P_i;m_i,S_i(\theta)/m_i\right)
   \prod_j \pi_j(\theta_j).

For original bins each :math:`m_i=m`. A grouped fit uses :math:`m_i=m k_i`,
where :math:`k_i` is its verified number of original powers. The stored
posterior records temporal *m*, group counts, first original Fourier bin and
original Fourier resolution. The common mean at each group center is assumed
throughout that group, including for posterior predictive draws. Calibrated
QPO assessment continues to require original Fourier bins.

The sampler uses inverse-prior-CDF coordinates on the unit cube. In these
coordinates the inverse transformation's Jacobian cancels the normalized
physical prior, leaving the full Gamma likelihood as the target density.
The likelihood is not divided by the number of bins or the averaging factor.

Stored ``log_prior`` values describe normalized physical-coordinate priors.
Stored ``log_posterior`` values are ``log_likelihood + log_prior``: an
unnormalized posterior density kernel. Bayesian evidence is not computed.

Sampling uses a pinned ``emcee`` ensemble sampler in the existing scientific
worker. The request records walkers, warmup steps, retained steps, seed and
predictive-draw count. Warmup is discarded; retained chains are not silently
thinned. Local random streams keep initialization, sampling and prediction
reproducible within the recorded software environment.

Work and storage limits are checked before sampling. A large combination of
frequency bins, walkers and steps is refused with an explanation; the service
does not change the fitted bins to make the request smaller. Cancellation stops
the worker and preserves the previous recorded result.

Interpreting diagnostics
------------------------

The result displays traces, marginal distributions, parameter correlation and
quantile summaries. Autocorrelation estimates, effective sample sizes and
Monte Carlo errors quantify aspects of sampling precision. These diagnostics
are heuristic: a completed run does not prove that every posterior mode was
explored.

Short, stuck or poorly mixing chains remain explicitly qualified. Their
quantiles are provisional summaries rather than an assertion of reliable
credible intervals. Prior-boundary warnings identify samples concentrated
against declared support. Fixed parameters are identified separately.

Walkers in one ``emcee`` ensemble are correlated and are not independent chains
for a Gelman–Rubin diagnostic. This workflow does not report an R-hat from
those walkers. See the `official emcee autocorrelation guidance
<https://emcee.readthedocs.io/en/stable/tutorials/autocorr/>`_.

Predictive checks
-----------------

Two different bands are shown:

* **Mean-model bands** describe uncertainty in the underlying mean PSD
  ``S(frequency)`` across retained parameter draws.
* **Observed-power bands** additionally draw Gamma-distributed powers with
  the parent's effective averaging factor for each bin. They describe the larger scatter of a new
  periodogram under the declared model.

Predictions use a separate recorded random stream and bounded frequency
tiles. Full stored bands retain the original selected frequencies. The bands
are pointwise quantiles at each bin, not simultaneous coverage across the
whole spectrum. They are conditional model checks, not a calibrated QPO
detection probability.

The model remains evaluated at Fourier-bin centers without observation-window
convolution or frequency-bin integration. MCMC does not remove those model
assumptions. Posterior Lorentzian widths below the original resolution receive
an explicit qualification.

Saving, reopening and exporting
-------------------------------

Each posterior has its own immutable ID, parent-fit identity and source-spectrum
identity. Its full numerical record includes the retained chain, physical
log densities, parameter order, priors, sampling settings, diagnostics,
predictions, RNG information, warnings and software versions. Sampler objects
and executable functions are not serialized.

Renderer charts use a bounded, labeled view with recorded frequency, step,
walker and draw indices. That view has a different schema from the full
scientific product and does not authorize full-chain export by itself.
Adequate-diagnostics claims in a full product are checked against its retained
chain. A historical view without that full product keeps its recorded numbers
but is explicitly unverified and cannot display a verified adequate result.

Projects preserve the complete backend product and the separate unsent draft.
Reopening displays the stored result read-only without sampling again.
Utilities → I/O Functionality exports the complete retained sample table
through the existing exclusive-publication workflow. Rows retain step/walker
order and metadata records fixed parameters, priors, predictions, diagnostics
and both parent identities. ECSV, JSON and FITS are verified by independently
reopening the files before publication. Exports do not substitute the display
preview for the full chain.

An adequate full continuum posterior can also supply physical parameter draws
for the simulation-based model checks described in :doc:`assessment`.
