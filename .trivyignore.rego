# Package-wide Trivy exception, next to .trivyignore.yaml (which can only name
# single advisory IDs). Read by every image scan in ci.yml and release.yml.
#
# linux-libc-dev (runner image): Ubuntu's kernel headers for building against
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

ignore if {
	input.PkgName == "linux-libc-dev"
	time.now_ns() < review_by
}
