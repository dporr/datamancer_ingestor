# datamancer_apks
This is Open Security Training's datamancer APK dataset needing further analysisi.

Check awesome courses at https://ost2.fyi
# [Contributos/Users] getting started


# [Maintainers] Getting started

These instructions will allow you to send a bulk of APKs to expand the current dataset. You don't need to download the whole dataset if you don't desire to, this will save you bandwidth and disk.

0) Sparse-clone this repo. If you want the whole dataset skip step 0 and go to step 1 directly.
```sh
git clone --filter=blob:none --no-checkout <REPO_URL>
cd folder
git sparse-checkout init --no-cone
cat > .git/info/sparse-checkout <<'EOF'
/* #Include everyting in .
!/*/ #Exclude all subfolders of .
 /assets/** #explicitly add folder
EOF
```
1) Create a repo on your preferred git provider and add deploy keys (at least yours if you won't have contributors).
[Gitlab instructions](https://docs.gitlab.com/user/project/deploy_keys/)
[Github instructions](https://docs.github.com/en/authentication/connecting-to-github-with-ssh/managing-deploy-keys)

2) Configure your local clone to use your deployment [private] key 
```sh
git config core.sshCommand "ssh -i ~/.ssh/id_rsa_work"
git config --get core.sshCommand
```
2) Run the tool 
```python3 apk_ingest.py```

3) When updates are big in size and number of objects is advised to optmize them locally before pushing them
```sh
git gc
git repack -adf 
git push
```

4) PR to the main repo. Maintainers and trusted contributor's PRs will be auto-approved. 

Sequence diagram on how the tool works:
![img](assets/datamancer_ingest_sequence_diag.png)
