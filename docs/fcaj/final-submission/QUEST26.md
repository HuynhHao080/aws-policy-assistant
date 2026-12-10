# QUEST 26 — Nghiệm thu SS1 trên tài khoản cô lập

Ứng viên QUEST 25 giữ 63/63 triển khai offline, 61/61 cấu hình, 29 nút và 34 kết nối. Production R7-RC2 vẫn ở mức 60/63 đã ghi nhận. CI của [PR #6](https://github.com/HuynhHao080/aws-policy-assistant/pull/6) áp dụng cho ứng viên đóng băng. QUEST 26 bổ sung công cụ triển khai và QA. Trạng thái 37 dòng runtime trong [ma trận SS1](TRACEABILITY.csv) giữ nguyên.

## Tiếp tục sau hai cổng AWS

Tài khoản đích 308374654946, stack `policyos-ss1-acceptance`, Singapore. Dùng hồ sơ MFA `policyos-ss1`, Change Set đã duyệt và Python 3.12 với boto3, requests và pypdf. Giữ hồ sơ, fixture và evidence ngoài Git. Chạy từ worktree ứng viên.

~~~powershell
$bundle = 'C:\Users\accli\Documents\Project\policyos-q25c-production-release'
$fixtures = 'C:\Users\accli\Documents\Project\policyos-runtime-fixtures'
$state = Join-Path $bundle 'quest26-deployment-state'
$run = Join-Path $bundle ('quest26-qa-' + [guid]::NewGuid())
python -B -m scripts.ss1_isolated_release check-local --bundle $bundle
python -B -m scripts.ss1_isolated_acceptance check-local --bundle $bundle --fixtures $fixtures
~~~

Chỉ hai lệnh trên chạy ngoại tuyến. Chờ quota case `179689017400292` và quyền gọi Global Claude Haiku 5.5. `execute` xác minh quota áp dụng tối thiểu 113 và một Converse tổng hợp, so Change Set 68 Add, template Processed, VersionId và SHA-256 của hai ZIP và template. Runner lưu intent trước khi gửi CloudFormation. Rollback tự động giữ nguyên. Sau timeout, gián đoạn hoặc kết quả ghi mơ hồ, tiếp tục bằng `status`. Nếu stack rollback, giữ intent và đọc stack events. Chỉ tiếp tục phát hành sau CREATE_COMPLETE.

~~~powershell
New-Item -ItemType Directory -Path $state -ErrorAction Stop
python -B -m scripts.ss1_isolated_release execute --bundle $bundle --state-dir $state
python -B -m scripts.ss1_isolated_release status --bundle $bundle
# Khi stack là CREATE_COMPLETE:
python -B -m scripts.ss1_isolated_release verify --bundle $bundle
python -B -m scripts.ss1_isolated_release inspect-controls --bundle $bundle
python -B -m scripts.ss1_isolated_release frontend --bundle $bundle --state-dir $state
python -B -m scripts.ss1_isolated_release verify-public --bundle $bundle
~~~

Dừng chuỗi khi có lỗi. `verify` đối chiếu 56 tuyến, 55 JWT, integration, inventory, sáu Lambda, bảy bảng, chín alarm và Recovery. `inspect-controls` đọc cấu hình Signup Guard, runtime IAM boundary, mapping, hai DLQ, SNS và Budget bằng bootstrap đúng tài khoản. `frontend` tự lấy API, Cognito và CloudFront từ stack cô lập, dùng ghi có điều kiện và đặt index cuối. Khi chạy lại, kiểm checksum và metadata trước khi bỏ qua object đã có. Nếu smoke gặp cache cũ, đợi cache hết hạn hoặc thực hiện invalidation riêng cho distribution cô lập.

## Nghiệm thu tính năng

Attach chính sách QA theo physical pool và bảng metadata như gói `isolated-ss1/ADMINISTRATOR.md`.

~~~powershell
python -B -m scripts.ss1_isolated_acceptance run --bundle $bundle --fixtures $fixtures --run-dir $run
# Sau gián đoạn, dùng lại cùng thư mục để chỉ tiếp tục dọn dẹp:
python -B -m scripts.ss1_isolated_acceptance cleanup --bundle $bundle --fixtures $fixtures --run-dir $run
python -B -m scripts.ss1_isolated_release observe-recovery --bundle $bundle
~~~

Hai tài khoản synthetic, bốn PDF ghim checksum, bảy trang đầu vào gồm một scan EN hai trang, bảy ca AI và một `/ask` bị từ chối theo quyền. Tổng trang đầu vào khác mức tính phí Textract. Runner kiểm upload thường và strict qua cùng `POST /documents/submit`, từ chối hash sai, gửi lặp có chủ đích, đọc bytes bản nguồn đã xử lý, JobId và OCR, quyền sở hữu, lịch sử và xóa. Lưu bằng chứng tổng hợp đã lọc trước khi phán quyết. Cleanup xác nhận terminal trong DynamoDB, Cognito vắng và S3 không còn version/delete marker. POST S3 mơ hồ cần đối soát độc lập trước khi chốt cleanup.

## Đối chiếu 37 dòng runtime còn mở

| Dòng | Thực hiện | Bằng chứng đạt |
|---|---|---|
| 02, 48, 61 | Browser với hai context, CloudFront cô lập và Hosted UI | Đăng nhập, upload PDF chuẩn qua giao diện, phân biệt thao tác API và POST multipart S3, đợi processed, mở preview, hỏi F1/C1/E2, mở đúng trang nguồn, kiểm history/tenant, desktop/mobile và logout. Xác minh JWT hết hạn bị 401 qua API. Giữ status, host/path và request ID đã lọc. Xóa và kiểm terminal. |
| 04, 12 | `verify`, `inspect-controls` và kiểm IAM | Bảy bảng ACTIVE, bindings chính xác, IAM trust và inline policy đọc qua GetRole/ListRolePolicies/GetRolePolicy cùng boundary. Phép thử quyền dương/âm chỉ dùng tài khoản synthetic. |
| 08, 33 | Public signup thật | Email nhận mã thuộc chủ dự án. So hai counter Signup Guard trong bảng Usage trước/sau một signup và thời điểm invocation. Xác nhận email, đăng nhập, xóa terminal. `AdminCreateUser` chỉ phục vụ QA API. |
| 10 | QA `run` | F1 30 ngày/trang 1, C1 7 ngày làm việc/trang 2, E1/E2 refusal và không nguồn, X2 đúng PDF A/B và đúng trang 1, O1/O2 đúng trang 2/1. Giữ grounded, answer, citation, request ID, version/hash. |
| 13–16, 18, 36, 39, 41–43, 55 | `inspect-controls` và QA `run` | Stream ARN đúng bảng, mapping UUID đúng Dispatcher, queue và Worker; giữ submit, doc/version/hash, parser hoặc OCR branch và terminal. Để xác nhận từng cạnh, cần event/dispatch identity tương quan với cả hai đầu. |
| 20, 21, 31, 40, 46 | Hai ca DLQ native | Document: synthetic hard timeout, cùng delivery/generation qua retry, SQS tự redrive theo maxReceiveCount=3, terminal và không false DLQ cho stale delivery. Dispatch: lỗi tại stream mapping, giữ UUID, sequence range, OnFailure envelope và queue metric. Cần fault fixture và quyền phục hồi đúng scope, sau đó restore mapping, drain, đối soát tombstone/S3. Gửi trực tiếp vào DLQ không đủ. |
| 22, 23, 32, 45 | `observe-recovery` và ca active/expired lease, ambiguous PUT | Hai UTC minute liên tiếp có cả rule và Lambda invocations. So state trước/sau, generation và VersionId; active lease giữ nguyên, expired lease phục hồi đúng bản. PUT mơ hồ cần bằng chứng cấp operation và không double seal. |
| 25–27, 44, 47, 49, 51, 52 | Log/metric, alarm, SNS, Event History | Gắn cửa sổ UTC với synthetic run, log IDs đã lọc, đúng metric dimension. Dùng tín hiệu ca native DLQ để kiểm alarm history và receipt email cùng topic. Đối chiếu CloudTrail Event History cho thao tác quản lý stack. |
| 29 | `inspect-controls` và kiểm người nhận | Budget USD theo tháng, 50/80/100%, người nhận đã duyệt qua DescribeSubscribersForNotification. Dùng thư Budget tự nhiên khi cần xác nhận giao thư. |

Browser xác thực, signup công khai, fault fixture native, Recovery xử lý ca thực, tracing từng cạnh và receipt SNS vẫn cần thao tác/quan sát trong tài khoản cô lập. Giữ evidence và đối chiếu cleanup trước teardown. Chỉ đóng từng dòng runtime với evidence đúng phạm vi.


## Kịch bản live bổ sung

Chỉ chạy sau hai cổng AWS và sau `verify`, `inspect-controls`, `verify-public`. Các kịch bản bind vào stack và pool thật của tài khoản 308374654946. Chạy từng kịch bản, giữ thư mục riêng ngoài Git, giữ MFA trong terminal. Browser dùng operator. Signup/Recovery/DLQ dùng bootstrap cô lập cho các thao tác fixture và đọc bằng chứng mà operator không được cấp. Duy trì quyền QA hiện hành để dọn bằng ứng dụng. Không cần sửa IAM, mapping, Lambda, alarm hoặc template.

~~~powershell
$pw = Join-Path $env:LOCALAPPDATA 'npm-cache\_npx\e41f203b7505f1fb\node_modules\playwright'
$chrome = node -e "process.stdout.write(require(process.argv[1]).chromium.executablePath())" $pw
$browser = Join-Path $state 'browser'
$signup = Join-Path $state 'signup'
$recovery = Join-Path $state 'recovery'
$dispatch = Join-Path $state 'dispatch-dlq'
$document = Join-Path $state 'document-dlq'

python -B -m scripts.ss1_isolated_identity browser run --live --bundle $bundle --run-dir $browser --fixtures $fixtures --playwright $pw --chromium $chrome
python -B -m scripts.ss1_isolated_identity signup run --live --bundle $bundle --run-dir $signup
python -B -m scripts.ss1_isolated_operations recovery start --live --bundle $bundle --run-dir $recovery --fixtures $fixtures
python -B -m scripts.ss1_isolated_operations dispatch-dlq start --live --bundle $bundle --run-dir $dispatch
python -B -m scripts.ss1_isolated_operations dispatch-dlq collect --live --bundle $bundle --run-dir $dispatch
python -B -m scripts.ss1_isolated_operations document-dlq start --live --bundle $bundle --run-dir $document --sns
~~~

| Kịch bản | Kỳ vọng và bằng chứng |
|---|---|
| Browser | Hai context Cognito thật, một upload PDF thường qua UI, VersionId/hash đọc lại từ metadata, preview, F1 page 1, E2 refusal, lịch sử, tenant, desktop/mobile và logout. Tối đa hai ask. Lưu bước và request ID đã lọc. Sau đó dọn qua ứng dụng, kiểm tài khoản, job và các object version. |
| Signup | Chủ hộp thư nhập email alias dành riêng cho run và mã Cognito. Public SignUp tăng đúng một lượt ở cả hai counter, ConfirmSignUp và JWT /me khớp subject. Nếu chưa xác nhận, cleanup chỉ dùng bootstrap trên đúng alias/sub đã tạo trong pool cô lập. Nếu đã xác nhận, dùng app deletion. |
| Recovery | Một account, hai bản upload đã xác minh VersionId/hash. Cấy hai lease trên metadata của chính fixture bằng conditional write. Không tự invoke Recovery: job hết lease phải tự về processed với đúng phiên bản và đúng một cặp output, job còn lease giữ nguyên. Cleanup cả hai qua app. |
| Dispatch DLQ | Một dòng synthetic với dispatch_id kiểu Number khiến Dispatcher báo thất bại theo sequence. Chứng minh OnFailure qua function ARN, stream/shard và sequence đọc lại đúng item, rồi xóa đúng receipt và dòng điều kiện. |
| Document DLQ | Một message chỉ gửi vào source queue cho ID synthetic không tồn tại. Lambda từ chối và SQS tự redrive. Xác nhận body và DeadLetterQueueSourceArn. Đây là ca native retry với lỗi xử lý, không phải mô phỏng hard timeout. |
| SNS | Cùng ca Document DLQ, từ alarm OK và đúng một subscription email đã xác nhận. Chờ alarm tự kích hoạt. Owner xuất nguyên thư từ hộp thư đã xác nhận; công cụ đối chiếu sender/recipient, ARN, topic, thời điểm CloudWatch action và nội dung ALARM, chỉ lưu SHA-256 thư. |

Document DLQ có thể mất hơn 36 phút do visibility timeout 720 giây. Dùng lại `collect` trên cùng thư mục nếu chưa có bằng chứng. Khi SNS hoạt động, export email thành tệp `.eml` riêng tư. Receipt ban đầu vẫn để visible nhằm tạo metric thật; khi đã đối chiếu thư, runner xóa message và xác minh cleanup.

~~~powershell
python -B -m scripts.ss1_isolated_operations document-dlq collect --live --bundle $bundle --run-dir $document --email-file $ownerMailboxExport
# Nếu gián đoạn, dùng đúng scenario, đúng run-dir và phase cleanup. Ví dụ:
python -B -m scripts.ss1_isolated_identity browser cleanup --live --bundle $bundle --run-dir $browser
python -B -m scripts.ss1_isolated_operations recovery cleanup --live --bundle $bundle --run-dir $recovery
~~~

Nếu bỏ phép thử SNS, `document-dlq cleanup` chỉ đối soát DLQ rồi dọn receipt đã xác minh. Với timeout hoặc write mơ hồ, giữ journal, kiểm trạng thái và tiếp tục thu bằng chứng. Match không rõ, email sai scope hay có message lạ thì giữ lại để điều tra. Chạy thêm tải hoạt động cùng thời điểm sẽ làm mất tương quan của ca synthetic; giữ stack yên trong cửa sổ kiểm tra. Không coi kịch bản chuẩn bị và mock là kết quả live.

Tài liệu dịch vụ về [DynamoDB OnFailure](https://docs.aws.amazon.com/lambda/latest/dg/services-dynamodb-errors.html), [thuộc tính nguồn SQS](https://docs.aws.amazon.com/AWSSimpleQueueService/latest/APIReference/API_Message.html) và [CloudWatch/SNS](https://docs.aws.amazon.com/AmazonCloudWatch/latest/monitoring/Notify_Users_Alarm_Changes.html).
