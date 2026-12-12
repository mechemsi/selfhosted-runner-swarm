# Package-wide Trivy exception, next to .trivyignore.yaml (which can only name
# single advisory IDs). Loaded only by the runner-image scans in ci.yml
# (docker-build-scan) and release.yml (matrix image runner).
#
# linux-libc-dev from Ubuntu (runner image): Ubuntu's kernel headers for building against
# the kernel ABI; the package ships no kernel and no running code. A container
# runs on the host's kernel, which the host's own updates patch. Every kernel
# CVE in the Ubuntu feed lands on this package, so per-ID entries would break
# the release on each new one. Approved by the owner 2026-12-12.
#
# Review by 2027-03-12: after that date the exception stops matching and the
# scans flag linux-libc-dev again, so the question is asked again.
package trivy

import rego.v1

default ignore := false

review_by := time.parse_rfc3339_ns("2027-03-12T00:00:00Z")

# Ubuntu's package only (the runner image's base), by PURL: a Debian or other
# distro's linux-libc-dev in the dashboard or orchestrator image stays flagged.
ignore if {
	startswith(input.PkgIdentifier.PURL, "pkg:deb/ubuntu/linux-libc-dev@")
	time.now_ns() < review_by
}
