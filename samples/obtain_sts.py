"""Request a cloud role's STS credentials using the configured IDaaS identity."""

import argparse

from cloud_idaas.core.factory import IDaaSCredentialProviderFactory
from cloud_idaas.pam_client import IDaaSPamClient


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("role_external_id", help="PAM cloud role external ID")
    parser.add_argument(
        "--duration-seconds", type=int,
        help="requested STS duration (900–43200 seconds); omit for the PAM default",
    )
    args = parser.parse_args()

    IDaaSCredentialProviderFactory.init()
    response = IDaaSPamClient().obtain_cloud_account_role_access_credential(
        args.role_external_id, duration_seconds=args.duration_seconds,
    )
    credential = response.cloud_account_role_access_credential
    for vendor, token in (
        ("Alibaba Cloud", credential.alibaba_cloud_sts_token),
        ("AWS", credential.aws_sts_token),
        ("Tencent Cloud", credential.tencent_cloud_sts_token),
    ):
        if token is not None and token.expiration:
            print(f"{vendor} STS expires at {token.expiration}")


if __name__ == "__main__":
    main()
