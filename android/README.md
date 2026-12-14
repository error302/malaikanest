# Malaika Nest on Google Play

The Android app uses Chrome’s Trusted Web Activity to open the live Django storefront. It targets Android 16 (API 36), supports Android 7.0 and later, and uses package `com.malaikanest.shop`. The initial release is version `1.0.0` (code `1`). Use a higher version code for each later upload.

## Build and upload

Install Android SDK Platform 36 and a JDK supported by Gradle 9.1. Set `ANDROID_HOME` to the SDK and `JAVA_HOME` to the JDK. From this directory, run `./gradlew.bat :app:assembleDebug :app:lintRelease` for local verification. For a Play upload, set `MALAIKA_PLAY_UPLOAD_KEYSTORE` and `MALAIKA_PLAY_UPLOAD_PASSWORD` in the build process and run `./gradlew.bat --no-daemon :app:bundleRelease`. The expected alias is `malaika-play-upload`, with the same password as the PKCS#12 keystore. The bundle goes to `app/build/outputs/bundle/release/`. Keep a secure backup of the upload keystore and its password outside the repository.

Create a free Shopping app in Play Console. Use English (United Kingdom) and Kenya as the initial availability. Upload the signed bundle to a test track with Play App Signing. The Django settings include the public distribution certificate from Play Console. If Google rotates the key, update the setting or set `PLAY_APP_SIGNING_SHA256` in the production Django environment. Verify `https://malaikanest.com/.well-known/assetlinks.json` returns HTTP 200 with JSON and matches Play Console’s Digital Asset Links snippet. Then install from the Play test track and verify that the storefront launches without browser controls. The upload certificate and the Play distribution certificate serve different purposes.

## Main store listing

**Name** Malaika Nest

**Short description** Shop baby and kids’ clothing, newborn essentials and Mtumba in Kenya.

**Full description**

Find baby and children’s clothing at Malaika Nest, a shop based in Likoni, Mombasa. Browse by age, explore newborn essentials and gifts, and find Mtumba pieces for your family.

Choose a size or colour, save items for later, and add your favourites to your bag. Place an order for delivery across Kenya or choose pickup at Tawakal Toto Wear in Likoni. Follow your order and find your receipt when it’s ready.

- **Support email** orders@malaikanest.com
- **Website** https://malaikanest.com/
- **Privacy policy** https://malaikanest.com/privacy-policy/
- **Account deletion URL** https://malaikanest.com/account/delete/

Use the 512 × 512 app icon, the 1024 × 500 feature graphic, and at least two screenshots from the Play-installed app. Capture the home page, catalogue and product detail without personal or order data. Keep the listing aimed at parents and other adult shoppers.

## App content and review

- In App access, describe guest browsing and checkout. Give Google a reusable review account for account-only features if the declaration requires it. Use a dedicated fixture without customer history and keep review credentials in Play Console.
- Complete the ads, target audience, content rating and other declarations shown on the dashboard. Purchases are for physical goods and use the storefront checkout.
- Map Data safety to the deployed storefront as well as the Android shell. Check account name, email, phone, addresses, purchase history, payment references, search, analytics and any location submitted for delivery. Verify each field’s purpose, whether collection is optional, and how the live delivery, payment, email, analytics, media and hosting providers handle it. Use the live privacy-policy and account-deletion URLs after checking them anonymously.
- Assign the support mailbox to an owner before enabling public distribution. Verify ownership of the requesting account through a reply and confirmation to the registered email address. Use the staff account workflow to remove the verified customer profile and related cart, address and saved-item records. Review any other data associated with the account, including provider copies, and retain only records needed for order fulfilment, disputes or legal obligations. Confirm the outcome to the customer. Test the full support workflow with an isolated account first.
- Test install and updates, product links, search, product variants, bag, account access, checkout errors, offline recovery and order tracking. Use fixtures for payment verification. Check the storefront at 360 px, tablet and desktop widths and test the Play build on Android hardware.
- Check the Production card in Play Console. If Google applies the new-personal-account gate, run the closed test with at least 12 continuously opted-in testers for 14 days, record feedback and changes, then apply for production access. Complete Google’s review before rollout.
