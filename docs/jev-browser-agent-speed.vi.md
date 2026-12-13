# Có Jev rồi mà Browser Agent vẫn chậm? Thử bớt hỏi model xem sao

## Tản mạn

Hẹ hẹ, chào anh em. Thử tưởng tượng mình nhờ agent một việc rất bình thường:

> “Lọc giúp mình mấy đơn `Pending`.”

Chọn `Pending` → bấm `Apply filters` → thấy bảng cập nhật. Làm tay thì có tí việc. Còn nếu mở log của một agent viết theo kiểu “việc gì cũng hỏi model”, anh em có thể thấy nó hỏi đại loại thế này:

> “Giờ làm gì?” → “Làm trên nút nào?” → “Bảng còn loading, giờ làm gì?” → “Bảng lên rồi, xong chưa?”

**Ủa, bảng đang loading thì cứ đợi bảng chứ hỏi model làm gì?**

![Editorial illustration of a browser agent choosing one control](assets/jev-browser-agent-speed/cover.webp)

Đấy là cái mình muốn bàn trong bài này. Anh em **đã có Jev rồi**, không cần cài thêm gì để hiểu ví dụ. Mình giữ nguyên model, chỉ đổi cách xếp việc: cái nào cần chọn thì hỏi Jev, cái nào code biết chắc thì để code làm.

## 1. Chọn “làm gì” với “làm vào đâu” luôn một lượt

![One Jev request selects the action and target](assets/jev-browser-agent-speed/one-decision.svg)

Ví dụ trên trang vừa có dropdown `Status`, vừa có nút `Apply filters`. Nếu mình hỏi “nên click hay chọn dropdown?” trước, đợi Jev trả lời rồi mới hỏi “cụ thể chọn mục nào?” thì mất hai lượt chờ.

Thay vào đó, [gom các câu hỏi vào một request](https://docs.typesafe.ai/primitives/choice#good-practice-ask-more-than-one-question-per-request): làm gì, nếu click thì click nút nào, nếu chọn dropdown thì chọn mục nào. Jev trả về *chọn dropdown* thì mình lấy đáp án về dropdown. Có đáp án cho nút click cũng bỏ qua, không chạy cả hai nhé.

À, nếu agent của anh em **đã làm chung một request** thì mục này xong rồi. Đừng refactor cho có. Xem mục tiếp theo xem mình đang gửi thừa cái gì.

## 2. Lọc theo status thì gửi khung lọc, mắc gì gửi cả bảng?

![Keep status options and Apply filters; omit unrelated page content](assets/jev-browser-agent-speed/compact-state.svg)

Để chọn bộ lọc, Jev cần biết: `Status` đang là `All`, có lựa chọn `Pending`, và có nút `Apply filters`. Nó chưa cần đọc tên khách của từng đơn bên dưới, cũng chẳng cần xem sidebar có bao nhiêu menu.

**Cắt bớt được thì cắt, nhưng đừng cắt mất nút cần bấm.** Cách debug khá đơn giản: mở request ra, tìm xem ID của `Pending` và `Apply filters` có trong đó không. Không có thì sửa đoạn đọc trang hoặc mở rộng vùng quan sát. Đổi prompt không làm một ID bị bỏ đi tự xuất hiện trở lại.

## 3. Loading thì chờ. Đừng bắt model ngồi canh spinner

![Wait for the page result without polling the model](assets/jev-browser-agent-speed/wait-for-signal.svg)

Bấm `Apply filters` xong, bảng chưa hiện ngay. Chỗ này dễ viết thành vòng lặp kiểu *đọc trang → hỏi Jev → Jev bảo đợi → đọc trang → hỏi lại*. Chờ thì vẫn phải chờ, chỉ khác là mình tốn thêm vài request.

Mình sẽ chờ bằng code: đợi tín hiệu **danh sách mới đã tải xong**, đặt thời hạn cho nó, rồi đọc lại kết quả. [Playwright](https://playwright.dev/docs/actionability#assertions), chẳng hạn, có assertion tự đợi điều kiện mong muốn. Hết thời hạn thì xem thao tác đã có hiệu lực chưa; đừng tiện tay bấm lại `Apply filters` chỉ vì lần trước chưa thấy phản hồi.

## 4. Thấy kết quả rồi mà còn hỏi “xong chưa?”

![If the Pending filter is verified, finish without another decision](assets/jev-browser-agent-speed/local-verification.svg)

Giả sử trên màn hình đã hiện **bộ lọc đang áp dụng: Pending** và bảng đã tải xong. Code đọc được hai thứ đó thì cho agent dừng luôn. Cần gì gửi cả trang sang Jev thêm một lần để nó bảo “ừ, xong rồi”?

Có một cái bẫy ở đây: **dropdown hiện `Pending` ≠ bảng đã lọc theo `Pending`.** Phải đọc trạng thái ở phần kết quả. Bảng không có đơn nào vẫn có thể là kết quả đúng; đừng dùng số dòng lớn hơn 0 làm điều kiện thành công.

Một [ca đo nhỏ](evidence/browser-operation-improvements/paired-completion.json) chạy hai cách, mỗi cách bốn lượt và đều đúng 4/4. Nhánh hỏi model để kết thúc dùng tổng cộng **12 lượt Jev**, nhánh để code kiểm dùng **4 lượt**. Không phải web nào cũng giảm như vậy. Cái hay là biết chính xác mình bỏ được **loại câu hỏi nào**.

## 5. Cuối cùng, đo thử xem nhanh hơn thật không

![Measure success rate, verified latency, and model requests on the same tasks](assets/jev-browser-agent-speed/measure-verified.svg)

Chạy lại **cùng một bộ tác vụ**, ghi ba số thôi:

- **Đúng bao nhiêu lần?** Ca bỏ cuộc cũng phải tính.
- **Mất bao lâu để thấy kết quả đúng?** Báo `BLOCKED` trong 1 giây thì không thể đem khoe nhanh hơn ca làm xong trong 2 giây được.
- **Hỏi Jev bao nhiêu lần?** Nếu còn gọi model khác để sinh chữ điền form thì đếm riêng.

Tóm lại, nếu làm ngay một việc hôm nay, mình sẽ mở log và tìm cái request **chỉ để hỏi lại điều code đã biết**. Bỏ được nó thì bớt một lượt chờ, không cần đổi model. Còn nếu agent cứ chọn mãi không ra nút đúng? Quay lên mục 2: xem thử mình có gửi nút đó cho nó chưa đã.
